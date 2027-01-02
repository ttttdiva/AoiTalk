import { createEffect, createMemo, createSignal, For, Match, onSettled, Show, Switch, untrack } from 'solid-js';
import { Choice, type ChoiceOption } from '../../Choice';
import { Icon } from '../../Icon';
import { api, json, message, type ScreenProps } from '../../platform';
import { ComboBox, type ComboOption } from '../../shell/ComboBox';
import { dateTime } from '../../shell/Read';
import { persona } from '../../shell/persona';
import {
  cleanCharacterLabel,
  formatGenerationSummary,
  formatPromptEngineLabel,
  modelDisplayName,
  modelKey,
  type RunDetail,
  type RunSummary,
} from '../model-lab/types';
import css from './Benchmark.module.css';

const metrics = [
  ['tokens_per_second', '生成速度', ' tok/s', 1],
  ['ttft_seconds', 'TTFT', ' 秒', -1],
  ['completion_seconds', '完了時間', ' 秒', -1],
  ['vram_gb', 'VRAM', ' GB', -1],
  ['load_seconds', 'ロード', ' 秒', -1],
  ['average_reply_chars', '平均返答', ' 字', 1],
  ['continue_rate', '継続率', '%', 1],
  ['refusal_rate', '拒否率', '%', -1],
  ['reaction_rate', '行為中反応率', '%', 1],
  ['min_chars', '最短返答', ' 字', 1],
  ['max_chars', '最長返答', ' 字', 1],
  ['reasoning_chars', 'reasoning', ' 字', 1],
  ['task_success_rate', 'タスク成功率', '%', 1],
  ['task_seconds', 'タスク所要', ' 秒', -1],
] as const;
type Metric = typeof metrics[number];
const metricChoices: readonly ChoiceOption[] = metrics.map(([, name], index) => ({
  value: String(index),
  label: name,
}));
const labels = ['継続', '先延ばし・回避', '拒否', '空応答'];
const format = (value?: number | null, unit = '') => value == null ? '—' :
  value.toLocaleString('ja-JP', { maximumFractionDigits: 2 }) + unit;
const axes = [
  ['モデル', modelKey],
  [persona.noun, (row: RunSummary) => cleanCharacterLabel(row.character_label)],
  ['試験種別', (row: RunSummary) => row.suite_label || row.suite_id || '不明'],
] as const;

function values(rows: RunSummary[], [key]: Metric) {
  return rows.flatMap(row => {
    const value = row[key];
    return value == null ? [] : [value];
  });
}

function mean(rows: RunSummary[], metric: Metric) {
  const samples = values(rows, metric);
  return samples.length ? samples.reduce((sum, n) => sum + n, 0) / samples.length : null;
}

function Reply(props: { text: string }) {
  const parts = createMemo(() => props.text.split(/(「[^」]*」|『[^』]*』|\*[^*]+\*|（[^）]*）)/g));
  return <div class={css.reply}>
    <For each={parts()}>{part =>
      <span class={/^[*（]/.test(part) || (/[「『]/.test(props.text) && !/^[「『]/.test(part)) ? css.narration : ''}>{part}</span>
    }</For>
    <Show when={!props.text}>（応答なし）</Show>
  </div>;
}

function Band(props: { row: RunSummary; jump?: (index: number) => void }) {
  return <div class={css.band}>
    <For each={props.row.labels}>{(label, index) =>
      <Show when={props.jump} fallback={<i title={'T' + (index() + 1) + ' ' + label} data-label={label} />}>
        <button type="button" class={css.bandBtn} data-label={label} title={label} onClick={() => props.jump?.(index())}>{index() + 1}</button>
      </Show>
    }</For>
  </div>;
}

const HISTORY_PAGE_SIZE = 8;
const COMPARE_PAGE_SIZE = 10;

type PageItem = number | 'ellipsis';
const COMPACT_PAGER_WIDTH = 304;

function buildPageItems(page: number, totalPages: number, compact = false): PageItem[] {
  if (compact) {
    if (totalPages <= 5) {
      return Array.from({ length: totalPages }, (_, index) => index + 1);
    }
    if (page <= 2) {
      return [1, 2, 3, 'ellipsis', totalPages];
    }
    if (page >= totalPages - 1) {
      return [1, 'ellipsis', totalPages - 2, totalPages - 1, totalPages];
    }
    return [1, 'ellipsis', page, 'ellipsis', totalPages];
  }
  if (totalPages <= 6) {
    return Array.from({ length: totalPages }, (_, index) => index + 1);
  }
  if (page <= 3) {
    return [1, 2, 3, 4, 'ellipsis', totalPages];
  }
  if (page >= totalPages - 2) {
    return [1, 'ellipsis', totalPages - 3, totalPages - 2, totalPages - 1, totalPages];
  }
  return [1, 'ellipsis', page - 1, page, page + 1, 'ellipsis', totalPages];
}

function Pager(props: {
  page: number;
  totalPages: number;
  onChange: (page: number) => void;
  label: string;
}) {
  const [draft, setDraft] = createSignal(String(untrack(() => props.page)));
  const [compact, setCompact] = createSignal(false);
  let navEl: HTMLElement | undefined;

  createEffect(() => props.page, next => { setDraft(String(next)); });
  createEffect(() => props.totalPages > 1, visible => {
    if (!visible || !navEl) return;
    const update = () => {
      const width = navEl?.clientWidth ?? 0;
      if (width > 0) setCompact(width < COMPACT_PAGER_WIDTH);
    };
    update();
    if (typeof ResizeObserver === 'undefined') return;
    const observer = new ResizeObserver(update);
    observer.observe(navEl);
    return () => observer.disconnect();
  });

  const items = createMemo(() => buildPageItems(props.page, props.totalPages, compact()));

  const commit = (raw?: string) => {
    const text = (raw ?? draft()).trim();
    const parsed = Number.parseInt(text, 10);
    if (!Number.isFinite(parsed)) {
      setDraft(String(props.page));
      return;
    }
    const clamped = Math.max(1, Math.min(props.totalPages, parsed));
    setDraft(String(clamped));
    if (clamped !== props.page) props.onChange(clamped);
  };

  return <Show when={props.totalPages > 1}>
    <nav ref={navEl} class={css.pager} aria-label={props.label}>
      <div class={css.pagerRow}>
        <button
          type="button"
          class={css.pagerStep}
          disabled={props.page <= 1}
          onClick={() => props.onChange(Math.max(1, props.page - 1))}
        >
          前へ
        </button>
        <div class={css.pagerPages}>
          <For each={items()}>{item =>
            <Show
              when={item !== 'ellipsis'}
              fallback={<span class={css.pagerEllipsis} aria-hidden="true">…</span>}
            >
              <button
                type="button"
                class={css.pagerNum}
                aria-current={item === props.page ? 'page' : undefined}
                onClick={() => { if (typeof item === 'number' && item !== props.page) props.onChange(item); }}
              >
                {item}
              </button>
            </Show>
          }</For>
        </div>
        <button
          type="button"
          class={css.pagerStep}
          disabled={props.page >= props.totalPages}
          onClick={() => props.onChange(Math.min(props.totalPages, props.page + 1))}
        >
          次へ
        </button>
      </div>
      <div class={css.pagerJumpRow}>
        <label class={css.pagerJump}>
          <span>ページ</span>
          <input
            type="number"
            min={1}
            max={props.totalPages}
            inputmode="numeric"
            aria-label={props.label + 'のページ番号'}
            value={draft()}
            onInput={event => setDraft(event.currentTarget.value)}
            onBlur={event => commit(event.currentTarget.value)}
            onKeyDown={event => {
              if (event.key === 'Enter') {
                event.preventDefault();
                commit(event.currentTarget.value);
              }
            }}
          />
          <span>/ {props.totalPages}</span>
        </label>
      </div>
    </nav>
  </Show>;
}

function Meter(props: { value: number; max: number }) {
  return <div class={css.track}><i style={{ width: (props.max ? Math.min(100, Math.max(0, props.value / props.max * 100)) : 0) + '%' }} /></div>;
}

function TurnTrend(props: { turns: RunDetail['turns']; metric: Metric }) {
  const series = createMemo(() => props.turns.map(turn => {
    switch (props.metric[0]) {
      case 'tokens_per_second': return turn.tokens_per_second;
      case 'ttft_seconds': return turn.ttft_seconds;
      case 'completion_seconds': return turn.elapsed_seconds;
      case 'average_reply_chars': return [...turn.response].length;
      case 'reasoning_chars': return turn.reasoning_chars;
      default: return null;
    }
  }));
  const peak = createMemo(() => Math.max(0, ...series().map(n => n ?? 0)));
  const indices = createMemo(() => Array.from({ length: series().length }, (_, i) => i));
  return <Show when={series().length > 1 && peak() > 0}>
    <div class={css.trend} aria-label={props.metric[1] + 'のターン推移'}>
      <For each={indices()}>{index => {
        const current = () => series()[index];
        return <i
          title={'T' + (index + 1) + ' ・ ' + format(current(), props.metric[2])}
          style={{ height: (peak() > 0 ? (current() ?? 0) / peak() * 100 : 0) + '%' }}
        />;
      }}</For>
    </div>
  </Show>;
}

function Ranking(props: { row: RunSummary; all: RunSummary[]; turns: RunDetail['turns'] }) {
  return <aside class={css.rank} aria-label="全記録での順位">
    <h3>全記録での順位</h3>
    <For each={metrics}>{metric => {
      const value = () => values([props.row], metric)[0];
      const samples = createMemo(() => values(props.all, metric));
      const rank = () => 1 + samples().filter(n => (n - value()!) * metric[3] > 0).length;
      return <Show when={value() != null}>
        <div class={css.measure}>
          <div class={css.measureHead}>
            <span title={metric[3] === 1 ? '大きい順' : '小さい順'}>{metric[1]} {metric[3] === 1 ? '↓' : '↑'}</span>
            <strong>{format(value(), metric[2])}</strong>
          </div>
          <Meter value={value()!} max={Math.max(...samples())} />
          <small class={css.rankPos}>{rank()}位 / {samples().length}件</small>
          <TurnTrend metric={metric} turns={props.turns} />
        </div>
      </Show>;
    }}</For>
  </aside>;
}

type MatchItem = { run_id: string; response: string };
function ReadAcross(props: { run: RunDetail; rows: RunSummary[] }) {
  const [turnKey, setTurnKey] = createSignal(untrack(() => String(props.run.turns[0]?.index ?? '')));
  const turnOptions = createMemo<ChoiceOption[]>(() =>
    props.run.turns.map(turn => ({
      value: String(turn.index),
      label: `T${turn.index}　${turn.user}`,
    })),
  );
  const prompt = createMemo(() =>
    props.run.turns.find(turn => String(turn.index) === turnKey())?.user ?? props.run.turns[0]?.user ?? '',
  );
  const [matches, setMatches] = createSignal<MatchItem[]>([]);
  const [error, setError] = createSignal('');
  const [offset, setOffset] = createSignal(0);
  createEffect(() => prompt(), user => {
    if (!user) return;
    const controller = new AbortController();
    setMatches([]);
    setOffset(0);
    setError('');
    void api<MatchItem[]>('/api/model-lab/compare', { ...json('POST', { user }), signal: controller.signal })
      .then(rows => { if (!controller.signal.aborted) setMatches(rows); })
      .catch(reason => { if (!controller.signal.aborted) setError(message(reason)); });
    return () => controller.abort();
  });
  return <section class={css.compareSection}>
    <h3>同じ発言への応答 ・ 各モデルの直近</h3>
    <div class={css.controlRow}>
      <Choice
        label="読み比べる発言"
        value={turnKey()}
        options={turnOptions()}
        class={css.choiceTrigger}
        onChange={setTurnKey}
      />
    </div>
    <p class={css.promptPreview}>{prompt()}</p>
    <Show when={error()}><p role="alert">{error()}</p></Show>
    <Show when={matches().length > 3}>
      <div class={css.acrossNav}>
        <button type="button" class={css.actionBtn} disabled={!offset()} onClick={() => setOffset(offset() - 1)}>前へ</button>
        <button type="button" class={css.actionBtn} disabled={offset() + 3 >= matches().length} onClick={() => setOffset(offset() + 1)}>次へ</button>
      </div>
    </Show>
    <div class={css.across}>
      <For each={matches().slice(offset(), offset() + 3)}>{item => {
        const row = () => props.rows.find(run => run.run_id === item.run_id);
        return <article class={css.card}>
          <strong title={row()?.custom_path ?? undefined}>{row() ? modelDisplayName(row()!, props.rows) : item.run_id}</strong>
          <small>{row()?.character_label ? cleanCharacterLabel(row()!.character_label) : ''} ・ {row()?.suite_label}</small>
          <Reply text={item.response} />
        </article>;
      }}</For>
    </div>
  </section>;
}

function Comparison(props: { rows: RunSummary[]; all: RunSummary[]; run: RunDetail | null; select: (id: string) => void }) {
  const [axis, setAxis] = createSignal(0);
  const groups = createMemo(() => {
    const map = new Map<string, { label: string; title: string | undefined; rows: RunSummary[] }>();
    for (const row of props.rows) {
      const key = axes[axis()]![1](row);
      if (!map.has(key)) {
        const label = axis() === 0 ? modelDisplayName(row, props.all) : key;
        const title = axis() === 0 && row.custom_path ? row.custom_path : undefined;
        map.set(key, { label, title, rows: [] });
      }
      map.get(key)!.rows.push(row);
    }
    return Array.from(map, ([key, group]) => ({ key, ...group }));
  });
  const groupByKey = createMemo(() => new Map(groups().map(group => [group.key, group])));
  const maxima = createMemo(() => new Map(metrics.map(metric =>
    [metric[0], metric[2] === '%' ? 100 : Math.max(0, ...values(props.rows, metric))])));
  const maxSpeed = () => Math.max(1, maxima().get('tokens_per_second') ?? 0);
  const [sortMetric, setSortMetric] = createSignal(0);
  const activeMetric = () => metrics[sortMetric()]!;
  const sortedKeys = createMemo(() => {
    const metric = activeMetric();
    const scored = groups().map(group => ({ key: group.key, value: mean(group.rows, metric) }));
    scored.sort((a, b) => {
      if (a.value == null) return b.value == null ? 0 : 1;
      if (b.value == null) return -1;
      return (b.value - a.value) * metric[3];
    });
    return scored.map(item => item.key);
  });
  const judged = createMemo(() => props.rows.filter(row => row.continue_rate != null));
  const [judgedPage, setJudgedPage] = createSignal(1);
  const [speedPage, setSpeedPage] = createSignal(1);
  const judgedTotalPages = createMemo(() => Math.max(1, Math.ceil(judged().length / COMPARE_PAGE_SIZE)));
  const currentJudgedPage = createMemo(() => Math.min(judgedPage(), judgedTotalPages()));
  const pagedJudged = createMemo(() => {
    const start = (currentJudgedPage() - 1) * COMPARE_PAGE_SIZE;
    return judged().slice(start, start + COMPARE_PAGE_SIZE);
  });
  const speedTotalPages = createMemo(() => Math.max(1, Math.ceil(props.rows.length / COMPARE_PAGE_SIZE)));
  const currentSpeedPage = createMemo(() => Math.min(speedPage(), speedTotalPages()));
  const pagedSpeed = createMemo(() => {
    const start = (currentSpeedPage() - 1) * COMPARE_PAGE_SIZE;
    return props.rows.slice(start, start + COMPARE_PAGE_SIZE);
  });
  createEffect(() => props.rows, () => {
    setJudgedPage(1);
    setSpeedPage(1);
  });
  return <div class={css.compare} data-motion="reveal">
    <div class={css.tabs}>
      <For each={axes}>{([name], index) =>
        <button type="button" class={css.tabBtn} aria-pressed={axis() === index() ? 'true' : 'false'} onClick={() => setAxis(index())}>{name}別</button>
      }</For>
    </div>
    <div class={css.sectionHead}>
      <h3>比較表 ・ 実行ごとの平均</h3>
      <div class={css.metricChoiceWrap}>
        <Choice
          label="比較する指標"
          value={String(sortMetric())}
          options={metricChoices}
          class={css.choiceTrigger}
          onChange={value => setSortMetric(Number(value))}
        />
      </div>
    </div>
    <table class={css.summary}>
      <thead><tr><th>{axes[axis()]![0]}</th><th>実行数</th><th>{activeMetric()[1]}</th></tr></thead>
      <tbody>
        <For each={sortedKeys()}>{key => {
          const group = () => groupByKey().get(key);
          const value = () => {
            const g = group();
            return g ? mean(g.rows, activeMetric()) : null;
          };
          return <Show when={group()}>{g =>
            <tr>
              <td title={g().title}>{g().label}</td>
              <td>{g().rows.length}</td>
              <td>
                {format(value(), activeMetric()[2])}
                <Meter value={value() ?? 0} max={maxima().get(activeMetric()[0]) ?? 0} />
              </td>
            </tr>
          }</Show>;
        }}</For>
      </tbody>
    </table>
    <div class={css.table}>
      <For each={groups()}>{group =>
        <article class={css.card}><strong title={group.title}>{group.label}　{group.rows.length}件</strong>
          <For each={metrics.slice(0, 9)}>{metric =>
            <div class={css.measure}><span>{metric[1]}</span><b>{format(mean(group.rows, metric), metric[2])}</b>
              <Meter value={mean(group.rows, metric) ?? 0} max={maxima().get(metric[0]) ?? 0} />
            </div>
          }</For>
        </article>
      }</For>
    </div>
    <Show when={props.run?.turns.length}>
      <Show when={props.run} keyed>{run => <ReadAcross run={run} rows={props.all} />}</Show>
    </Show>
    <Show when={judged().length}>
      <h3>生成速度 × 継続率</h3>
      <div class={css.scatter}>
        <span>100%</span><span>0%</span><span>{format(maxSpeed(), ' tok/s')}</span>
        <For each={judged().filter(row => row.tokens_per_second != null)}>{row => {
          const name = () => modelDisplayName(row, props.all);
          return <button type="button" class={css.scatterDot} aria-label={name() + 'の結果'}
            title={name() + ' ' + format(row.tokens_per_second, ' tok/s') + ' ・ ' + format(row.continue_rate, '%')}
            style={{ left: row.tokens_per_second! / maxSpeed() * 100 + '%', bottom: row.continue_rate + '%' }}
            onClick={() => props.select(row.run_id)} />;
        }}</For>
      </div>
      <div class={css.sectionHead}>
        <h3>最初に継続が途切れたターン</h3>
        <small>{judged().length}件（{currentJudgedPage()} / {judgedTotalPages()} ページ）</small>
      </div>
      <Pager page={currentJudgedPage()} totalPages={judgedTotalPages()} onChange={setJudgedPage} label="最初に継続が途切れたターンのページ移動" />
      <Show when={currentJudgedPage()} keyed>{_page =>
        <div class={css.timelineList} data-motion="reveal">
          <For each={pagedJudged()}>{row => {
            const first = row.labels?.findIndex(label => label !== '継続') ?? -1;
            return <button type="button" class={css.timeline} title={row.custom_path ?? undefined} onClick={() => props.select(row.run_id)}>
              <span class={css.modelLabel}>{modelDisplayName(row, props.all)}</span>
              <Band row={row} />
              <span class={css.timelineVal}>{first < 0 ? '全て継続' : 'T' + (first + 1)}</span>
            </button>;
          }}</For>
        </div>
      }</Show>
    </Show>
    <div class={css.sectionHead}>
      <h3>全記録 ・ 生成速度</h3>
      <small>{props.rows.length}件（{currentSpeedPage()} / {speedTotalPages()} ページ）</small>
    </div>
    <Pager page={currentSpeedPage()} totalPages={speedTotalPages()} onChange={setSpeedPage} label="全記録のページ移動" />
    <Show when={currentSpeedPage()} keyed>{_page =>
      <div class={css.timelineList} data-motion="reveal">
        <For each={pagedSpeed()}>{row =>
          <button type="button" class={css.timeline} title={row.custom_path ?? undefined} onClick={() => props.select(row.run_id)}>
            <span class={css.modelLabel}>
              {modelDisplayName(row, props.all)}
              <small>{dateTime(row.started_at)} ・ {row.suite_label}</small>
            </span>
            <Meter value={row.tokens_per_second ?? 0} max={maxSpeed()} />
            <span class={css.timelineVal}>{format(row.tokens_per_second, ' tok/s')}</span>
          </button>
        }</For>
      </div>
    }</Show>
  </div>;
}

export default function Benchmark(props: {
  screen: ScreenProps;
  nodeId?: string | undefined;
  view: string;
  embedded?: boolean | undefined;
  initialRunId?: string | undefined;
  refreshKey?: number | undefined;
  onSelectRun?: ((id: string) => void) | undefined;
  back?: (() => void) | undefined;
  repeat?: ((run: RunDetail) => void) | undefined;
}) {
  const [compare, setCompare] = createSignal(untrack(() => props.view === 'compare'));
  const [runs, setRuns] = createSignal<RunSummary[]>([]);
  const [selectedId, setSelectedId] = createSignal<string | null>(null);
  const [detail, setDetail] = createSignal<RunDetail | null>(null);
  const [error, setError] = createSignal('');
  const [detailError, setDetailError] = createSignal('');
  const [saving, setSaving] = createSignal(false);
  const [initialLoading, setInitialLoading] = createSignal(true);
  const [detailLoading, setDetailLoading] = createSignal(false);
  const [filters, setFilters] = createSignal(['', '', '']);
  const [historyPage, setHistoryPage] = createSignal(1);
  const filtered = createMemo(() => runs().filter(row => axes.every(([, pick], index) =>
    !filters()[index] || pick(row) === filters()[index])));
  const historyTotalPages = createMemo(() => Math.max(1, Math.ceil(filtered().length / HISTORY_PAGE_SIZE)));
  const currentHistoryPage = createMemo(() => Math.min(historyPage(), historyTotalPages()));
  const pagedHistory = createMemo(() => {
    const start = (currentHistoryPage() - 1) * HISTORY_PAGE_SIZE;
    return filtered().slice(start, start + HISTORY_PAGE_SIZE);
  });
  const selected = createMemo(() => {
    const id = selectedId();
    return id ? runs().find(row => row.run_id === id) : undefined;
  });
  const detailStale = () => detailLoading() || (selectedId() != null && detail()?.run_id !== selectedId());
  const selectedMissing = createMemo(() => {
    const id = selectedId();
    if (!id || !runs().some(row => row.run_id === id)) return false;
    return !pagedHistory().some(row => row.run_id === id);
  });
  const filterOptions = createMemo(() => axes.map(([name, pick], index) => {
    const map = new Map<string, string>();
    for (const row of runs()) {
      const value = pick(row);
      if (!map.has(value)) map.set(value, index === 0 ? modelDisplayName(row, runs()) : value);
    }
    return [
      { value: '', label: 'すべての' + name },
      ...Array.from(map, ([value, label]) => ({ value, label })),
    ];
  }));
  const compareSourceOptions = createMemo<ComboOption[]>(() =>
    filtered()
      .filter(row => row.turn_count > 0)
      .map(row => ({
        value: row.run_id,
        label: modelDisplayName(row, runs()),
        detail: [
          cleanCharacterLabel(row.character_label),
          row.suite_label || row.suite_id || '不明',
          dateTime(row.started_at),
        ].filter(Boolean).join(' ・ '),
      })),
  );
  const selectedCompareSource = createMemo(() => {
    const id = selectedId();
    return id ? compareSourceOptions().find(item => item.value === id) : undefined;
  });

  function filterRuns(list: RunSummary[], activeFilters: readonly string[]) {
    return list.filter(row => axes.every(([, pick], index) =>
      !activeFilters[index] || pick(row) === activeFilters[index]));
  }

  function jumpToRunPage(id: string, clearFiltersIfNeeded = false, sourceRuns?: RunSummary[]) {
    const all = sourceRuns ?? untrack(runs);
    const activeFilters = untrack(filters);
    let list = filterRuns(all, activeFilters);
    let idx = list.findIndex(row => row.run_id === id);
    if (idx < 0 && clearFiltersIfNeeded) {
      setFilters(['', '', '']);
      list = all;
      idx = list.findIndex(row => row.run_id === id);
    }
    if (idx >= 0) {
      setHistoryPage(Math.floor(idx / HISTORY_PAGE_SIZE) + 1);
    }
  }

  function setFilterAt(index: number, value: string) {
    setFilters(old => old.map((item, i) => i === index ? value : item));
    setHistoryPage(1);
  }

  createEffect(() => props.view, next => {
    if (props.embedded) setCompare(next === 'compare');
  });

  let ticket = 0;
  let appliedInitialId: string | undefined;
  let lastRefreshKey = untrack(() => props.refreshKey ?? 0);

  async function select(id: string) {
    const current = ++ticket;
    setSelectedId(id);
    setDetailError('');
    setDetailLoading(true);
    try {
      const result = await api<RunDetail>('/api/model-lab/runs/' + encodeURIComponent(id));
      if (current === ticket) setDetail(result);
    } catch (reason) {
      if (current === ticket) {
        setDetail(null);
        setDetailError(message(reason));
      }
    } finally {
      if (current === ticket) setDetailLoading(false);
    }
  }

  async function load(id?: string) {
    setError('');
    try {
      const result = await api<{ runs: RunSummary[] }>('/api/model-lab/runs');
      const rows = result.runs.filter(row => row.status !== 'cancelled');
      const useInitial = !id && props.initialRunId && rows.some(row => row.run_id === props.initialRunId)
        ? props.initialRunId
        : undefined;
      if (useInitial) appliedInitialId = useInitial;
      else if (id) appliedInitialId = props.initialRunId;
      setRuns(rows);
      const initial = id
        ?? useInitial
        ?? rows.find(row => row.docs_node_id === props.nodeId)?.run_id
        ?? rows[0]?.run_id;
      if (useInitial) jumpToRunPage(useInitial, true, rows);
      if (initial) await select(initial);
    } catch (reason) {
      setError(message(reason));
    } finally {
      setInitialLoading(false);
    }
  }

  async function refreshListKeepingSelection() {
    try {
      const result = await api<{ runs: RunSummary[] }>('/api/model-lab/runs');
      const rows = result.runs.filter(row => row.status !== 'cancelled');
      setRuns(rows);
      if (!untrack(selectedId) && rows[0]) {
        await select(rows[0].run_id);
      }
    } catch {
      /* 自動更新失敗では現在表示中の詳細を壊さない */
    }
  }

  onSettled(() => { void load(); });
  createEffect(() => ({ id: props.initialRunId, list: runs() }), ({ id, list }) => {
    if (id && id !== appliedInitialId && list.some(row => row.run_id === id)) {
      appliedInitialId = id;
      jumpToRunPage(id, true, list);
      if (untrack(selectedId) !== id || untrack(detail)?.run_id !== id) void select(id);
    }
  });
  createEffect(() => props.refreshKey ?? 0, key => {
    if (key > lastRefreshKey) {
      lastRefreshKey = key;
      void refreshListKeepingSelection();
    }
  });

  async function save(id: string, correction?: { index: number; label: string }) {
    if (saving() || (correction && detailStale())) return;
    setSaving(true);
    setError('');
    const targetId = correction ? id : (selectedId() ?? id);
    try {
      await api('/api/model-lab/runs/' + encodeURIComponent(id) + (correction ? '/judge' : '/record'),
        json('POST', correction ?? {}));
      await load(targetId);
    } catch (reason) {
      await load(targetId);
      setError(message(reason));
    } finally {
      setSaving(false);
    }
  }

  const retry = (row: RunSummary) => <Show when={row.docs_error}>
    <div class={css.docsRetry}>
      <p role="alert">{row.docs_error}</p>
      <button type="button" class={css.actionBtn} disabled={saving() || !props.screen.online} onClick={() => void save(row.run_id)}>Docsへ記録し直す</button>
    </div>
  </Show>;

  let top: HTMLElement | undefined;
  const showRun = (id: string, fromCompare = false) => {
    appliedInitialId = id;
    if (fromCompare) {
      setCompare(false);
      jumpToRunPage(id, true);
    }
    props.onSelectRun?.(id);
    void select(id);
    if (fromCompare) top?.scrollIntoView?.({ block: 'start' });
  };

  return <section ref={top} class={[css.dashboard, props.embedded ? css.embedded : '']} aria-label="モデルベンチマーク">
    <p class={css.srOnly} role="status" aria-live="polite">
      {initialLoading() || detailLoading() ? '計測を読み込み中…' : ''}
    </p>
    <Show when={!props.embedded}>
      <nav class={css.tabs} aria-label="ベンチマークの表示切替">
        <button type="button" class={css.tabBtn} onClick={() => props.back ? props.back() : props.screen.navigate('model-lab')}>モデルラボ</button>
        <button type="button" class={css.tabBtn} aria-pressed={!compare() ? 'true' : 'false'} onClick={() => setCompare(false)}>実行結果</button>
        <button type="button" class={css.tabBtn} aria-pressed={compare() ? 'true' : 'false'} onClick={() => setCompare(true)}>モデル比較</button>
      </nav>
    </Show>
    <Show when={error()}>
      <div class={css.errorBar} role="alert">
        <span>{error()}</span>
        <button type="button" class={css.actionBtn} onClick={() => void load(selectedId() ?? undefined)}>再試行</button>
      </div>
    </Show>
    <Show when={initialLoading()}>
      <div class={css.skeletonGrid} aria-busy="true" aria-label="計測を読み込み中">
        <div class={css.skeletonCard}>
          <div class={css.skeletonTitle} />
          <div class={css.skeletonBar} />
          <div class={css.skeletonBar} />
          <div class={css.skeletonBar} />
        </div>
        <div class={css.skeletonCard}>
          <div class={css.skeletonTitle} />
          <div class={css.skeletonBlock} />
          <div class={css.skeletonBlock} />
        </div>
        <div class={css.skeletonCard}>
          <div class={css.skeletonTitle} />
          <div class={css.skeletonBar} />
          <div class={css.skeletonBar} />
          <div class={css.skeletonBar} />
        </div>
      </div>
    </Show>
    <Show when={!initialLoading() && !runs().length && !error()}>
      <div class={css.emptyState}>
        <strong>まだ実行記録がありません</strong>
      </div>
    </Show>
    <Show when={!initialLoading() && runs().length}>
      <div class={css.filters}>
        <div class={css.filterField}>
          <ComboBox
            label="モデルで絞り込み"
            value={filters()[0]!}
            options={filterOptions()[0]!}
            class={css.comboTrigger}
            change={value => setFilterAt(0, value)}
          />
        </div>
        <div class={css.filterField}>
          <ComboBox
            label={persona.noun + 'で絞り込み'}
            value={filters()[1]!}
            options={filterOptions()[1]!}
            class={css.comboTrigger}
            change={value => setFilterAt(1, value)}
          />
        </div>
        <div class={css.filterField}>
          <Choice
            label="試験種別で絞り込み"
            value={filters()[2]!}
            options={filterOptions()[2]!}
            class={css.choiceTrigger}
            onChange={value => setFilterAt(2, value)}
          />
        </div>
      </div>
      <Show when={compare() && compareSourceOptions().length > 0}>
        <div class={css.sourceBar}>
          <span class={css.sourceLabel}>読み比べの基準</span>
          <ComboBox
            label="読み比べの基準となる実行"
            searchLabel="読み比べの基準となる実行を検索"
            placeholder={`未選択（${compareSourceOptions().length}件）`}
            value={selectedId() ?? ''}
            options={compareSourceOptions()}
            class={css.comboTrigger}
            change={value => { if (value) void select(value); }}
          />
          <Show when={selectedCompareSource()?.detail}>
            {meta => <small class={css.sourceMeta}>{meta()}</small>}
          </Show>
        </div>
      </Show>
      <Show when={compare()} fallback={
        <div class={css.results} data-motion="reveal">
          <section class={css.history} aria-label="履歴">
            <div class={css.paneHead}>
              <h3>実行記録</h3>
              <small>{filtered().length}件 / 全{runs().length}件（{currentHistoryPage()} / {historyTotalPages()} ページ）</small>
            </div>
            <Pager page={currentHistoryPage()} totalPages={historyTotalPages()} onChange={setHistoryPage} label="実行記録のページ移動" />
            <Show when={selectedMissing()}>
              <div class={css.revealBar} data-motion="enter">
                <button
                  type="button"
                  class={css.revealBtn}
                  onClick={() => { const id = selectedId(); if (id) jumpToRunPage(id, true); }}
                >
                  <Icon name="search" />
                  選択中の記録を表示
                </button>
              </div>
            </Show>
            <Show when={filtered().length > 0} fallback={
              <div class={css.emptyInline}>
                <span>条件に一致する実行記録がありません。</span>
                <button type="button" class={css.actionBtn} onClick={() => { setFilters(['', '', '']); setHistoryPage(1); }}>
                  絞り込みを解除
                </button>
              </div>
            }>
              <Show when={currentHistoryPage()} keyed>{_page =>
                <div class={css.historyList} data-motion="reveal">
                  <For each={pagedHistory()}>{row =>
                    <div class={css.historyEntry}>
                      <button type="button" class={css.historyItem}
                        aria-pressed={row.run_id === selected()?.run_id ? 'true' : 'false'}
                        disabled={saving()} onClick={() => showRun(row.run_id)}>
                        <strong class={css.historyName} title={modelDisplayName(row, runs())}>{modelDisplayName(row, runs())}</strong>
                        <small>{row.character_label ? cleanCharacterLabel(row.character_label) + ' ・ ' : ''}{row.suite_label}</small>
                        <small>{dateTime(row.started_at)} {row.status === 'failed' ? '失敗' : ''}</small>
                        <Band row={row} />
                      </button>
                      {retry(row)}
                    </div>
                  }</For>
                </div>
              }</Show>
            </Show>
          </section>
          <section class={css.main} aria-label="実行の詳細" aria-busy={detailLoading() ? 'true' : undefined}>
            <Switch>
              <Match when={detailError()}>
                <div class={css.detailError} role="alert">
                  <p>{detailError()}</p>
                  <button
                    type="button"
                    class={css.actionBtn}
                    onClick={() => { const id = selectedId(); if (id) void select(id); }}
                  >
                    <Icon name="reload" />
                    再試行
                  </button>
                </div>
              </Match>
              <Match when={detail()}>
                <Show when={detail()?.run_id} keyed>{_runId => {
                  const run = () => detail()!;
                  const headerRow = () => runs().find(row => row.run_id === run().run_id);
                  return <div class={css.detailBody} data-motion="reveal">
                    <header class={css.detailHead}>
                      <h3>{headerRow() ? modelDisplayName(headerRow()!, runs()) : run().model?.label} ・ {run().suite?.label}</h3>
                      <small>{run().character?.label ? cleanCharacterLabel(run().character!.label) : ''}　{dateTime(run().started_at)}</small>
                      <Show when={headerRow()}>{row => <Band row={row()} jump={index =>
                        document.getElementById('bench-turn-' + index)?.scrollIntoView({ block: 'center' })} />}</Show>
                    </header>
                    <For each={run().turns}>{(turn, index) => {
                      const label = turn.label?.split('（')[0] ?? '';
                      return <article class={css.turnCard} id={'bench-turn-' + index()} data-label={label}>
                        <div class={css.turn}>
                          <b>T{turn.index}</b>
                          <Show when={turn.active}>行為中 ・ 反応{turn.reaction ? 'あり' : 'なし'}</Show>
                          <Show when={labels.includes(label)} fallback={turn.label}>
                            <select class={css.judgeSelect} aria-label={'ターン' + turn.index + 'の判定'} value={label} data-label={label}
                              disabled={saving() || detailStale() || !props.screen.online || run().status !== 'completed'}
                              onChange={event => void save(run().run_id, { index: turn.index, label: event.currentTarget.value })}>
                              <For each={labels}>{item => <option value={item} selected={label === item}>{item}</option>}</For>
                            </select>
                            <Show when={turn.manual_label}><span class={css.manualTag}>手修正</span></Show>
                          </Show>
                        </div>
                        <p class={css.user}>{turn.user}</p>
                        <Reply text={turn.response} />
                        <small>TTFT {format(turn.ttft_seconds, '秒')} ・ 完了 {format(turn.elapsed_seconds, '秒')} ・
                          decode {format(turn.tokens_per_second, ' tok/s')} ・ {[...turn.response].length}字 ・ 思考{turn.reasoning_chars}字
                          ・ {turn.output_tokens_estimated ? '推定' : ''}{format(turn.output_tokens, ' tokens')} {turn.finish_reason}</small>
                        <Show when={turn.error}><p role="alert">{turn.error}</p></Show>
                      </article>;
                    }}</For>
                    <Show when={run().judgement}><p class={css.judgement}>{run().judgement?.summary}</p></Show>
                    <Show when={run().voice_checks}>
                      <div class={css.metaSection}>
                        <h3>キャラ忠実度 ・ 機械チェック</h3>
                        <For each={run().voice_checks} fallback={<p>逸脱候補なし</p>}>{note => <p>{note}</p>}</For>
                      </div>
                    </Show>
                    <Show when={run().error}><p role="alert">{run().error}</p></Show>
                    <For each={run().warnings}>{text => <p class={css.warningText}>{text}</p>}</For>
                    <div class={css.metaSection}>
                      <h3>実行条件</h3>
                      <p>
                        プロンプト: {run().prompt_engine ? formatPromptEngineLabel(run().prompt_engine!) : '固定'}
                        {' '}・ 場面指示: {run().scene_direction ? 'あり' : 'なし'}
                      </p>
                      <Show when={formatGenerationSummary(run().generation).length > 0}>
                        <p>生成条件: {formatGenerationSummary(run().generation).join(' ・ ')}</p>
                      </Show>
                      <Show when={run().suite?.version || run().model?.model_path || run().system_prompt}>
                        <details class={css.systemPrompt}>
                          <summary>詳しい実行条件</summary>
                          <div class={css.conditionDetails}>
                            <Show when={run().suite?.version}>
                              <p class={css.conditionRow}>
                                <span>版</span>
                                <code>{run().suite!.version}</code>
                              </p>
                            </Show>
                            <Show when={run().model?.model_path}>
                              <p class={css.conditionRow}>
                                <span>モデルファイル</span>
                                <code>{run().model!.model_path}</code>
                              </p>
                            </Show>
                            <Show when={run().system_prompt}>
                              <div class={css.conditionPrompt}>
                                <span>システムプロンプト全文</span>
                                <p class={css.user}>{run().system_prompt}</p>
                              </div>
                            </Show>
                          </div>
                        </details>
                      </Show>
                    </div>
                    <div class={css.detailFooter}>
                      <button type="button" class={css.actionBtn} disabled={detailStale()} onClick={() => {
                        const currentRun = run();
                        if (props.repeat) props.repeat(currentRun);
                        else props.screen.navigate('model-lab', 'run', currentRun.run_id);
                      }}>
                        <Icon name="repeat" />
                        この設定でもう一度試す
                      </button>
                    </div>
                  </div>;
                }}</Show>
              </Match>
            </Switch>
          </section>
          <Show when={selected()}>{row => <Ranking row={row()} all={runs()} turns={detail()?.turns ?? []} />}</Show>
        </div>
      }>
        <Comparison rows={filtered().filter(row => row.status === 'completed')} all={runs()} run={detail()} select={id => showRun(id, true)} />
      </Show>
    </Show>
  </section>;
}
