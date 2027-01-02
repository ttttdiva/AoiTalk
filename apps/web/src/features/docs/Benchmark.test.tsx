import { fireEvent, render, waitFor, within } from '@solidjs/testing-library';
import { flush } from 'solid-js';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { ScreenProps } from '../../platform';
import type { RunDetail, RunSummary } from '../model-lab/types';
import Benchmark from './Benchmark';

const apiMock = vi.fn();

vi.mock('../../platform', () => ({
  api: (...args: unknown[]) => apiMock(...args),
  json: (method: string, body: unknown) => ({ method, body: JSON.stringify(body) }),
  message: (err: unknown) => (err instanceof Error ? err.message : String(err)),
}));

function makeRun(index: number, overrides: Partial<RunSummary> = {}): RunSummary {
  const num = String(index).padStart(2, '0');
  return {
    run_id: `run-${num}`,
    status: 'completed',
    started_at: `2026-12-26T00:${num}:00+09:00`,
    finished_at: `2026-12-26T00:${num}:30+09:00`,
    suite_id: index % 2 === 0 ? 'character-rp' : 'local-v1',
    suite_label: index % 2 === 0 ? 'キャラRP' : '速度・VRAM・タスク',
    suite_version: 'v1',
    model_id: index <= 10 ? 'model-alpha' : 'model-beta',
    model_label: index <= 10 ? `Alpha Model ${num}` : `Beta Model ${num}`,
    custom_path: null,
    character_slug: 'aoi',
    character_label: '琴葉葵（通常版）',
    prompt_engine: 'classic',
    tokens_per_second: 100 + index,
    ttft_seconds: 0.1 + index * 0.01,
    completion_seconds: 1.2 + index * 0.1,
    vram_gb: 8.5,
    load_seconds: 4.2,
    average_reply_chars: 48,
    task_seconds: null,
    task_success_rate: null,
    min_chars: 20,
    max_chars: 80,
    reasoning_chars: 0,
    continue_rate: 100,
    refusal_rate: 0,
    reaction_rate: 50,
    labels: ['継続', '継続'],
    turn_count: 2,
    turn_errors: 0,
    judgement: '継続2',
    error: null,
    docs_node_id: `node-${num}`,
    docs_error: null,
    ...overrides,
  };
}

function makeDetail(run: RunSummary): RunDetail {
  return {
    run_id: run.run_id,
    status: run.status,
    started_at: run.started_at,
    finished_at: run.finished_at,
    prompt_engine: run.prompt_engine,
    system_prompt: '',
    scene_direction: false,
    metrics: {},
    judgement: null,
    warnings: [],
    error: null,
    docs: run.docs_node_id ? { node_id: run.docs_node_id } : null,
    docs_error: null,
    benchmark: null,
    model: {
      id: run.model_id ?? 'model-1',
      label: run.model_label ?? run.model_id ?? '',
      runtime: 'llama_cpp',
      model_path: null,
    },
    suite: {
      id: run.suite_id ?? 'local-v1',
      label: run.suite_label ?? '',
      version: run.suite_version ?? '',
    },
    character: {
      slug: run.character_slug ?? 'aoi',
      name: '琴葉葵',
      label: run.character_label ?? '',
    },
    generation: { temperature: 0.7 },
    turns: [
      {
        index: 1,
        user: `質問 ${run.run_id}`,
        response: `応答本文 ${run.run_id}`,
        label: '継続',
        tokens_per_second: run.tokens_per_second,
        ttft_seconds: 0.1,
        elapsed_seconds: 1.0,
        reasoning_chars: 0,
        output_tokens: 24,
        output_tokens_estimated: false,
        finish_reason: 'stop',
        error: null,
      },
      {
        index: 2,
        user: `続き ${run.run_id}`,
        response: `応答2 ${run.run_id}`,
        label: '継続',
        tokens_per_second: (run.tokens_per_second ?? 100) + 5,
        ttft_seconds: 0.2,
        elapsed_seconds: 1.5,
        reasoning_chars: 0,
        output_tokens: 30,
        output_tokens_estimated: false,
        finish_reason: 'stop',
        error: null,
      },
    ],
  };
}

const screenProps: ScreenProps = {
  route: { section: 'model-lab', id: 'result' },
  online: true,
  navigate: vi.fn(),
  registerGuard: () => () => {},
} as unknown as ScreenProps;

function pickDropdown(view: ReturnType<typeof render>, triggerLabel: string, optionMatcher: string | RegExp) {
  fireEvent.click(view.getByRole('button', { name: triggerLabel }));
  flush();
  const list = view.getByRole('listbox');
  const option = within(list).getByRole('option', { name: optionMatcher });
  fireEvent.click(option);
  flush();
}

describe('Benchmark pagination, selection stability, and common controls', () => {
  const runs = Array.from({ length: 18 }, (_, i) => makeRun(i + 1));

  beforeEach(() => {
    apiMock.mockReset();
    apiMock.mockImplementation((path: string) => {
      if (path === '/api/model-lab/runs') {
        return Promise.resolve({ runs });
      }
      const match = path.match(/^\/api\/model-lab\/runs\/([^/]+)$/);
      if (match) {
        const found = runs.find(r => r.run_id === decodeURIComponent(match[1]!)) ?? runs[0]!;
        return Promise.resolve(makeDetail(found));
      }
      if (path === '/api/model-lab/compare') {
        return Promise.resolve([]);
      }
      return Promise.resolve({});
    });
  });

  it('paginates with numbered buttons, preserves selected detail, returns to selected run, and resets to page 1 on filter change', async () => {
    const view = render(() => <Benchmark screen={screenProps} view="result" embedded />);

    await waitFor(() => {
      expect(view.getByText('18件 / 全18件（1 / 3 ページ）')).toBeTruthy();
      expect(view.getByText('応答本文 run-01')).toBeTruthy();
    });

    const history = view.getByRole('region', { name: '履歴' });
    const pager = within(history).getByRole('navigation', { name: '実行記録のページ移動' });
    expect(within(pager).getByRole('button', { name: '1' })).toHaveAttribute('aria-current', 'page');
    expect(within(pager).getByRole('button', { name: '2' })).not.toHaveAttribute('aria-current');
    expect(within(pager).getByRole('button', { name: '3' })).not.toHaveAttribute('aria-current');

    // Page 1 shows first 8 runs (run-01..run-08), not run-09
    expect(within(history).getByText('Alpha Model 01')).toBeTruthy();
    expect(within(history).queryByText('Alpha Model 09')).toBeNull();
    expect(within(history).queryByRole('button', { name: '選択中の記録を表示' })).toBeNull();

    // Go to page 2 via page number button -> selected detail (run-01) remains visible and reveal button appears
    fireEvent.click(within(pager).getByRole('button', { name: '2' }));
    await waitFor(() => {
      expect(within(history).getByText('18件 / 全18件（2 / 3 ページ）')).toBeTruthy();
      expect(within(history).getByText('Alpha Model 09')).toBeTruthy();
    });
    expect(within(pager).getByRole('button', { name: '2' })).toHaveAttribute('aria-current', 'page');
    expect(view.getByText('応答本文 run-01')).toBeTruthy();
    expect(within(history).getByRole('button', { name: '選択中の記録を表示' })).toBeTruthy();

    // Direct page jump to page 3
    const pageInput = within(history).getByLabelText('実行記録のページ移動のページ番号') as HTMLInputElement;
    fireEvent.input(pageInput, { target: { value: '3' } });
    fireEvent.keyDown(pageInput, { key: 'Enter' });
    await waitFor(() => {
      expect(within(history).getByText('18件 / 全18件（3 / 3 ページ）')).toBeTruthy();
      expect(within(history).getByText('Beta Model 17')).toBeTruthy();
    });
    expect(view.getByText('応答本文 run-01')).toBeTruthy();

    // Click "選択中の記録を表示" -> returns to page 1 where run-01 lives
    fireEvent.click(within(history).getByRole('button', { name: '選択中の記録を表示' }));
    await waitFor(() => {
      expect(within(history).getByText('18件 / 全18件（1 / 3 ページ）')).toBeTruthy();
      expect(within(history).getByText('Alpha Model 01')).toBeTruthy();
    });
    expect(within(history).queryByRole('button', { name: '選択中の記録を表示' })).toBeNull();

    // Filter out run-01 (run-01 is local-v1) via Choice -> resets to page 1 and offers reveal button
    fireEvent.click(within(pager).getByRole('button', { name: '2' }));
    await waitFor(() => expect(within(history).getByText('18件 / 全18件（2 / 3 ページ）')).toBeTruthy());

    pickDropdown(view, '試験種別で絞り込み', 'キャラRP');
    await waitFor(() => {
      expect(view.getByText('9件 / 全18件（1 / 2 ページ）')).toBeTruthy();
    });
    // Selected run-01 is excluded by filter -> clicking "選択中の記録を表示" clears filters and shows run-01
    const revealAfterFilter = within(history).getByRole('button', { name: '選択中の記録を表示' });
    fireEvent.click(revealAfterFilter);
    await waitFor(() => {
      expect(view.getByText('18件 / 全18件（1 / 3 ページ）')).toBeTruthy();
      expect(within(history).getByText('Alpha Model 01')).toBeTruthy();
    });
  });

  it('renders ellipsis in Pager when there are many pages and opens initialRunId page directly', async () => {
    const manyRuns = Array.from({ length: 80 }, (_, i) => makeRun(i + 1)); // 10 pages
    apiMock.mockImplementation((path: string) => {
      if (path === '/api/model-lab/runs') return Promise.resolve({ runs: manyRuns });
      const match = path.match(/^\/api\/model-lab\/runs\/([^/]+)$/);
      if (match) {
        const found = manyRuns.find(r => r.run_id === decodeURIComponent(match[1]!)) ?? manyRuns[0]!;
        return Promise.resolve(makeDetail(found));
      }
      return Promise.resolve({});
    });

    // run-41 is on page 6 (index 40 -> floor(40/8)+1 = 6)
    const view = render(() => <Benchmark screen={screenProps} view="result" embedded initialRunId="run-41" />);
    await waitFor(() => {
      expect(view.getByText('80件 / 全80件（6 / 10 ページ）')).toBeTruthy();
      expect(view.getByText('応答本文 run-41')).toBeTruthy();
    });

    const history = view.getByRole('region', { name: '履歴' });
    const pager = within(history).getByRole('navigation', { name: '実行記録のページ移動' });
    // Page 6 of 10 -> 1 … 5 6 7 … 10
    expect(within(pager).getByRole('button', { name: '1' })).toBeTruthy();
    expect(within(pager).getByRole('button', { name: '5' })).toBeTruthy();
    expect(within(pager).getByRole('button', { name: '6' })).toHaveAttribute('aria-current', 'page');
    expect(within(pager).getByRole('button', { name: '7' })).toBeTruthy();
    expect(within(pager).getByRole('button', { name: '10' })).toBeTruthy();
    expect(within(pager).getAllByText('…')).toHaveLength(2);
  });

  it('keeps previous detail and ranking during re-selection, disables judge/repeat while loading, and reuses meter bars', async () => {
    let resolveSecond!: (value: RunDetail) => void;
    apiMock.mockImplementation((path: string) => {
      if (path === '/api/model-lab/runs') return Promise.resolve({ runs });
      if (path === '/api/model-lab/runs/run-01') return Promise.resolve(makeDetail(runs[0]!));
      if (path === '/api/model-lab/runs/run-02') {
        return new Promise<RunDetail>(resolve => { resolveSecond = resolve; });
      }
      return Promise.resolve({});
    });

    const view = render(() => <Benchmark screen={screenProps} view="result" embedded />);
    await waitFor(() => expect(view.getByText('応答本文 run-01')).toBeTruthy());

    const rankAside = view.getByRole('complementary', { name: '全記録での順位' });
    const firstBar = rankAside.querySelector('i');
    expect(firstBar).toBeTruthy();

    // Click run-02 while its fetch stays pending
    const history = view.getByRole('region', { name: '履歴' });
    fireEvent.click(within(history).getByRole('button', { name: /Alpha Model 02/ }));
    flush();

    const main = view.getByRole('region', { name: '実行の詳細' });
    // Previous detail stays mounted with aria-busy=true, and right ranking switches immediately to run-02 (102 tok/s)
    expect(main).toHaveAttribute('aria-busy', 'true');
    expect(within(main).getByText('応答本文 run-01')).toBeTruthy();
    expect(within(rankAside).getByText('102 tok/s')).toBeTruthy();
    expect(within(history).getByRole('button', { name: /Alpha Model 02/ })).toHaveAttribute('aria-pressed', 'true');

    // Judge select and repeat button are disabled while detail is loading
    expect(within(main).getByLabelText('ターン1の判定')).toBeDisabled();
    expect(within(main).getByRole('button', { name: 'この設定でもう一度試す' })).toBeDisabled();

    // Meter bar and TurnTrend bar DOM elements are reused (not recreated) so CSS transitions run smoothly
    expect(rankAside.querySelector('i')).toBe(firstBar);
    const trendBarsBefore = Array.from(rankAside.querySelectorAll('[aria-label$="のターン推移"] i'));
    expect(trendBarsBefore.length).toBeGreaterThan(0);

    // Resolve run-02 detail
    resolveSecond(makeDetail(runs[1]!));
    await waitFor(() => {
      expect(within(main).getByText('応答本文 run-02')).toBeTruthy();
      expect(main).not.toHaveAttribute('aria-busy');
    });
    expect(within(main).getByLabelText('ターン1の判定')).toBeEnabled();
    expect(within(main).getByRole('button', { name: 'この設定でもう一度試す' })).toBeEnabled();
    const trendBarsAfter = Array.from(rankAside.querySelectorAll('[aria-label$="のターン推移"] i'));
    expect(trendBarsAfter[0]).toBe(trendBarsBefore[0]);
  });

  it('shows error and retry in center pane on detail fetch failure without showing stale detail as selected run', async () => {
    let failOnce = true;
    apiMock.mockImplementation((path: string) => {
      if (path === '/api/model-lab/runs') return Promise.resolve({ runs });
      if (path === '/api/model-lab/runs/run-01') return Promise.resolve(makeDetail(runs[0]!));
      if (path === '/api/model-lab/runs/run-02') {
        if (failOnce) {
          failOnce = false;
          return Promise.reject(new Error('詳細の取得に失敗しました'));
        }
        return Promise.resolve(makeDetail(runs[1]!));
      }
      return Promise.resolve({});
    });

    const view = render(() => <Benchmark screen={screenProps} view="result" embedded />);
    await waitFor(() => expect(view.getByText('応答本文 run-01')).toBeTruthy());

    const history = view.getByRole('region', { name: '履歴' });
    fireEvent.click(within(history).getByRole('button', { name: /Alpha Model 02/ }));

    const main = view.getByRole('region', { name: '実行の詳細' });
    await waitFor(() => {
      expect(within(main).getByRole('alert')).toHaveTextContent('詳細の取得に失敗しました');
    });
    // Stale detail (run-01) must not be displayed under run-02
    expect(within(main).queryByText('応答本文 run-01')).toBeNull();

    // Retry recovers run-02 detail
    fireEvent.click(within(main).getByRole('button', { name: '再試行' }));
    await waitFor(() => {
      expect(within(main).getByText('応答本文 run-02')).toBeTruthy();
    });
  });

  it('supports compare source search inside ComboBox without a separate search box and paginates compare lists', async () => {
    const view = render(() => <Benchmark screen={screenProps} view="compare" embedded />);

    await waitFor(() => {
      expect(view.getByText('読み比べの基準')).toBeTruthy();
      expect(view.getByRole('button', { name: '読み比べの基準となる実行' })).toBeTruthy();
      expect(view.getByText(/琴葉葵（通常版） ・ 速度・VRAM・タスク ・ /)).toBeTruthy();
      expect(view.getAllByText('18件（1 / 2 ページ）').length).toBeGreaterThanOrEqual(2);
    });

    // Separate search input next to source dropdown is gone
    expect(view.queryByRole('searchbox')).toBeNull();

    // Open ComboBox and search by model name inside the ComboBox search field
    fireEvent.click(view.getByRole('button', { name: '読み比べの基準となる実行' }));
    flush();
    const comboSearch = view.getByRole('combobox', { name: '読み比べの基準となる実行を検索' });
    fireEvent.input(comboSearch, { target: { value: 'Beta Model 18' } });
    flush();

    const list = view.getByRole('listbox');
    expect(within(list).getAllByRole('option')).toHaveLength(1);
    expect(within(list).getByRole('option', { name: /Beta Model 18/ })).toBeTruthy();
  });

  it('opens the page containing the clicked run when navigating from compare view', async () => {
    const view = render(() => <Benchmark screen={screenProps} view="compare" />);
    await waitFor(() => {
      expect(view.getByRole('button', { name: 'Beta Model 18の結果' })).toBeTruthy();
    });

    // run-18 is on page 3 (index 17 -> floor(17/8)+1 = 3)
    fireEvent.click(view.getByRole('button', { name: 'Beta Model 18の結果' }));
    await waitFor(() => {
      expect(view.getByText('18件 / 全18件（3 / 3 ページ）')).toBeTruthy();
      expect(view.getByText('応答本文 run-18')).toBeTruthy();
    });
  });

  it('hides raw suite version and GGUF path inside closed 詳しい実行条件 and omits empty generation row', async () => {
    const rawPath = 'C:\\Models\\nested\\trial-long-model-name.gguf';
    const customRun = makeRun(1, {
      run_id: 'run-raw',
      suite_id: 'local-v1',
      suite_label: '速度・VRAM・タスク',
      suite_version: 'local-v1',
      model_label: 'trial-long-model-name',
      custom_path: rawPath,
    });
    const noGenRun = makeRun(2, {
      run_id: 'run-no-gen',
      suite_id: 'local-v1',
      suite_label: '速度・VRAM・タスク',
      suite_version: 'local-v1',
      model_label: 'Model Without Gen',
    });

    apiMock.mockImplementation((path: string) => {
      if (path === '/api/model-lab/runs') return Promise.resolve({ runs: [customRun, noGenRun] });
      if (path === '/api/model-lab/runs/run-raw') {
        return Promise.resolve({
          ...makeDetail(customRun),
          prompt_engine: 'classic',
          scene_direction: true,
          system_prompt: 'システム指示の全文です。',
          generation: { temperature: 0.7, max_tokens: 600 },
          model: { id: 'lab-trial', label: 'trial-long-model-name', runtime: 'llama_cpp', model_path: rawPath },
        });
      }
      if (path === '/api/model-lab/runs/run-no-gen') {
        return Promise.resolve({
          ...makeDetail(noGenRun),
          prompt_engine: null,
          scene_direction: false,
          system_prompt: '',
          generation: {},
          model: { id: 'model-2', label: 'Model Without Gen', runtime: 'llama_cpp', model_path: null },
        });
      }
      return Promise.resolve({});
    });

    const view = render(() => <Benchmark screen={screenProps} view="result" embedded />);
    const main = await view.findByRole('region', { name: '実行の詳細' });
    await waitFor(() => expect(within(main).getByText(/プロンプト: 通常 ・ 場面指示: あり/)).toBeTruthy());

    // 主表示は日本語名で短く出し、版とフルパスは閉じた details の中にしまう
    expect(within(main).getByText('生成条件: 温度 0.7 ・ 最大トークン 600')).toBeTruthy();
    const details = main.querySelector('details')!;
    expect(details).toBeTruthy();
    expect(details.open).toBe(false);
    expect(details.querySelector('summary')).toHaveTextContent('詳しい実行条件');

    const conditionsSection = details.parentElement!;
    const primaryTexts = Array.from(conditionsSection.children)
      .filter(el => el !== details)
      .map(el => el.textContent ?? '')
      .join(' ');
    expect(primaryTexts).not.toContain('local-v1');
    expect(primaryTexts).not.toContain(rawPath);

    expect(details.textContent).toContain('local-v1');
    expect(details.textContent).toContain(rawPath);
    expect(details.textContent).toContain('システム指示の全文です。');

    // 左の実行記録の長いモデル名には表示名の title が付く（生パスではない）
    const history = view.getByRole('region', { name: '履歴' });
    const nameEl = within(history).getByText('trial-long-model-name');
    expect(nameEl).toHaveAttribute('title', 'trial-long-model-name');

    // 生成条件が無い時は空の行や生成条件行を出さない
    fireEvent.click(within(history).getByRole('button', { name: /Model Without Gen/ }));
    await waitFor(() => expect(within(main).getByText(/プロンプト: 固定 ・ 場面指示: なし/)).toBeTruthy());
    expect(within(main).queryByText(/生成条件:/)).toBeNull();
    const noGenDetails = main.querySelector('details')!;
    const noGenParagraphs = Array.from(noGenDetails.parentElement!.children).filter(el => el.tagName === 'P');
    expect(noGenParagraphs.every(p => p.textContent!.trim().length > 0)).toBe(true);
  });

  it('reduces numbered buttons in narrow pager width while keeping direct page input', async () => {
    const manyRuns = Array.from({ length: 160 }, (_, i) => makeRun(i + 1)); // 20 pages
    apiMock.mockImplementation((path: string) => {
      if (path === '/api/model-lab/runs') return Promise.resolve({ runs: manyRuns });
      const match = path.match(/^\/api\/model-lab\/runs\/([^/]+)$/);
      if (match) {
        const found = manyRuns.find(r => r.run_id === decodeURIComponent(match[1]!)) ?? manyRuns[0]!;
        return Promise.resolve(makeDetail(found));
      }
      return Promise.resolve({});
    });

    const origResizeObserver = globalThis.ResizeObserver;
    const listeners = new Set<ResizeObserverCallback>();
    class MockResizeObserver {
      private cb: ResizeObserverCallback;
      constructor(cb: ResizeObserverCallback) { this.cb = cb; }
      observe() { listeners.add(this.cb); }
      unobserve() {}
      disconnect() { listeners.delete(this.cb); }
    }
    vi.stubGlobal('ResizeObserver', MockResizeObserver);
    try {
      // run-73 is on page 10 (index 72 -> floor(72/8)+1 = 10)
      const view = render(() => <Benchmark screen={screenProps} view="result" embedded initialRunId="run-73" />);
      await waitFor(() => {
        expect(view.getByText('160件 / 全160件（10 / 20 ページ）')).toBeTruthy();
      });

      const history = view.getByRole('region', { name: '履歴' });
      const pager = within(history).getByRole('navigation', { name: '実行記録のページ移動' });
      // Default (normal width): 1 … 9 10 11 … 20
      expect(within(pager).getByRole('button', { name: '9' })).toBeTruthy();
      expect(within(pager).getByRole('button', { name: '10' })).toHaveAttribute('aria-current', 'page');
      expect(within(pager).getByRole('button', { name: '11' })).toBeTruthy();
      expect(within(pager).getByText('ページ')).toBeTruthy();

      // Narrow width (260px): reduces to 1 … 10 … 20
      Object.defineProperty(pager, 'clientWidth', { configurable: true, value: 260 });
      for (const cb of listeners) cb([], {} as ResizeObserver);
      flush();
      await waitFor(() => {
        expect(within(pager).queryByRole('button', { name: '9' })).toBeNull();
        expect(within(pager).queryByRole('button', { name: '11' })).toBeNull();
      });
      expect(within(pager).getByRole('button', { name: '1' })).toBeTruthy();
      expect(within(pager).getByRole('button', { name: '10' })).toHaveAttribute('aria-current', 'page');
      expect(within(pager).getByRole('button', { name: '20' })).toBeTruthy();
    } finally {
      vi.stubGlobal('ResizeObserver', origResizeObserver);
    }
  });
});
