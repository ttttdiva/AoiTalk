import { modelLabel } from '../modelAvailability';
import { createEffect, createMemo, createSignal, For, Match, onSettled, Show, Switch } from 'solid-js';
import { Choice, type ChoiceOption } from '../../Choice';
import { Icon } from '../../Icon';
import { api, json, message, type ScreenProps } from '../../platform';
import { ComboBox, type ComboOption } from '../../shell/ComboBox';
import { dateTime } from '../../shell/Read';
import { RefreshOnReturn } from '../../shell/RefreshOnReturn';
import Benchmark from '../docs/Benchmark';
import styles from './ModelLabPage.module.css';
import {
  cleanCharacterLabel,
  customModelDisplayName,
  docsStateLabel,
  fmtMetric,
  formatCharacterOptionDetail,
  formatCharacterOptionLabel,
  formatPromptEngineLabel,
  modelDisplayName,
  normalizeModelPath,
  pickDefaultCharacter,
  sameModelPath,
  type ActiveRun,
  type CustomModelOption,
  type HfFileOption,
  type HfFilesResponse,
  type Options,
  type RemoteModelOption,
  type RunDetail,
  type RunSummary,
  type SuiteOption,
} from './types';

const CUSTOM_MODEL = '__custom__';
const TRIED_CUSTOM_PREFIX = '__custom_tried__:';
const HF_PREFIX = '__hf__:';
const HF_REPO_RE = /^[A-Za-z0-9][A-Za-z0-9._-]*\/[A-Za-z0-9][A-Za-z0-9._-]*$/;

function parseHfRepo(raw: string): string | null {
  const text = raw.trim();
  if (!text) return null;
  if (text.startsWith('http://') || text.startsWith('https://')) {
    try {
      const url = new URL(text);
      if (!['huggingface.co', 'www.huggingface.co', 'hf.co', 'www.hf.co'].includes(url.hostname.toLowerCase())) {
        return null;
      }
      const parts = url.pathname.split('/').filter(Boolean);
      if (parts.length < 2) return null;
      const candidate = `${parts[0]}/${parts[1]}`;
      return HF_REPO_RE.test(candidate) ? candidate : null;
    } catch {
      return null;
    }
  }
  const parts = text.replace(/^\/+|\/+$/g, '').split('/').filter(Boolean);
  if (parts.length >= 2 && ['huggingface.co', 'www.huggingface.co', 'hf.co', 'www.hf.co'].includes(parts[0]!.toLowerCase())) {
    parts.shift();
  }
  if (parts.length < 2) return null;
  const candidate = `${parts[0]}/${parts[1]}`;
  return HF_REPO_RE.test(candidate) ? candidate : null;
}

const stageLabel: Record<string, string> = {
  downloading: 'ダウンロード中',
  registering: '登録中',
  preparing: '準備中',
  loading: 'モデル読み込み中',
  running: '実行中',
  recording: 'Docsへ記録中',
  restoring: '常駐モデルを戻しています',
  finished: '終了',
};

function formatStageLabel(stage: string): string {
  return stageLabel[stage] ?? '処理中';
}

type LabView = 'run' | 'result' | 'compare';

function viewFromRoute(id?: string): LabView {
  if (id === 'result' || id === 'compare') return id;
  return 'run';
}

export default function ModelLabPage(props: ScreenProps) {
  const allowed = () =>
    import.meta.env.VITE_AOITALK_PROFILE !== 'enterprise' &&
    props.capabilities?.profile === 'personal' &&
    props.user?.role === 'admin';

  return (
    <Show when={allowed()} fallback={<div class="centered" role="alert">この画面は利用できません。</div>}>
      <LabWorkspace {...props} />
    </Show>
  );
}

function LabWorkspace(props: ScreenProps) {
  const [options, setOptions] = createSignal<Options | null>(null);
  const [runs, setRuns] = createSignal<RunSummary[]>([]);
  const [active, setActive] = createSignal<ActiveRun | null>(null);
  const [loading, setLoading] = createSignal(true);
  const [loadError, setLoadError] = createSignal('');
  let errorCounter = 0;
  let noticeCounter = 0;
  const [error, setError] = createSignal<{ id: number; text: string } | null>(null);
  const [notice, setNotice] = createSignal<{ id: number; text: string } | null>(null);
  const showError = (text: string) => setError(text ? { id: ++errorCounter, text } : null);
  const showNotice = (text: string) => setNotice(text ? { id: ++noticeCounter, text } : null);
  const [starting, setStarting] = createSignal(false);
  const [cancelling, setCancelling] = createSignal(false);
  const [recording, setRecording] = createSignal('');

  const [suiteId, setSuiteId] = createSignal('');
  const [modelId, setModelId] = createSignal('');
  const [hfResult, setHfResult] = createSignal<HfFilesResponse | null>(null);
  const [hfLoading, setHfLoading] = createSignal(false);
  const [hfError, setHfError] = createSignal('');
  let hfDebounce: number | undefined;
  let hfAbort: AbortController | undefined;
  let hfLastRepo = '';
  const [customPath, setCustomPath] = createSignal('');
  const [customContext, setCustomContext] = createSignal('');
  const [customGpuLayers, setCustomGpuLayers] = createSignal('');
  const [customRuntime, setCustomRuntime] = createSignal('');
  const [customVram, setCustomVram] = createSignal('');
  const [characterSlug, setCharacterSlug] = createSignal('');
  const [promptEngine, setPromptEngine] = createSignal('classic');
  const [systemPrompt, setSystemPrompt] = createSignal('');
  // ターンは安定したオブジェクトで持ち、その場編集で textarea を作り直さない。
  const [turns, setTurns] = createSignal<{ text: string }[]>([]);
  const [turnRevision, setTurnRevision] = createSignal(0);
  const [temperature, setTemperature] = createSignal('');
  const [topP, setTopP] = createSignal('');
  const [topK, setTopK] = createSignal('');
  const [maxTokens, setMaxTokens] = createSignal('');
  const [thinking, setThinking] = createSignal('default');
  const [detailsOpen, setDetailsOpen] = createSignal(false);
  const [focusRunId, setFocusRunId] = createSignal<string | undefined>(undefined);
  const [runsRevision, setRunsRevision] = createSignal(0);
  const [finishedNotice, setFinishedNotice] = createSignal<{
    runId: string;
    status: 'done' | 'failed' | 'cancelled';
    detail?: string | null;
  } | null>(null);
  let activeCardEl: HTMLElement | undefined;
  let scrollToActiveOnRun = false;

  const view = createMemo<LabView>(() => viewFromRoute(props.route.id));
  const suite = createMemo(() => options()?.suites.find(row => row.id === suiteId()));
  const model = createMemo(() => options()?.models.find(row => row.id === modelId()));
  const selectedRemote = createMemo<RemoteModelOption | undefined>(() =>
    options()?.remote_models?.find(row => row.id === modelId()),
  );
  const hfEntries = createMemo(() => {
    const res = hfResult();
    if (!res) return [];
    return res.files.map((file: HfFileOption) => ({
      value: `${HF_PREFIX}${res.repo_id}::${file.filename}`,
      repo_id: res.repo_id,
      file,
    }));
  });
  const selectedHf = createMemo(() => hfEntries().find(item => item.value === modelId()));

  function handleModelQueryChange(raw: string) {
    window.clearTimeout(hfDebounce);
    const repo = parseHfRepo(raw);
    if (!repo) {
      hfAbort?.abort();
      setHfLoading(false);
      setHfError('');
      return;
    }
    if (repo === hfLastRepo && hfResult()?.repo_id === repo) return;
    hfDebounce = window.setTimeout(() => {
      hfAbort?.abort();
      const controller = new AbortController();
      hfAbort = controller;
      setHfLoading(true);
      setHfError('');
      void api<HfFilesResponse>(
        '/api/model-lab/hf/files?repo=' + encodeURIComponent(repo),
        { signal: controller.signal },
      )
        .then(res => {
          if (controller.signal.aborted) return;
          hfLastRepo = res.repo_id;
          setHfResult(res);
          const pick = res.recommended_filename ?? res.files[0]?.filename;
          if (pick) setModelId(`${HF_PREFIX}${res.repo_id}::${pick}`);
        })
        .catch(reason => {
          if (controller.signal.aborted) return;
          setHfError(message(reason));
        })
        .finally(() => {
          if (!controller.signal.aborted) setHfLoading(false);
        });
    }, 350);
  }
  const triedCustomEntries = createMemo(() => {
    const list = options()?.custom_models ?? [];
    const registered = options()?.models ?? [];
    const seen = new Set<string>();
    return list.map((entry, index) => {
      let value = TRIED_CUSTOM_PREFIX + (normalizeModelPath(entry.model_path) || entry.last_run_id || String(index));
      if (seen.has(value)) value = `${value}#${index}`;
      seen.add(value);
      return {
        value,
        entry,
        displayLabel: customModelDisplayName(entry, list, registered),
      };
    });
  });
  const selectedTriedCustom = createMemo(() => triedCustomEntries().find(item => item.value === modelId()));
  const isTriedCustom = () => !!selectedTriedCustom();
  const isAnyCustomModel = () => modelId() === CUSTOM_MODEL || isTriedCustom();
  const isBenchmark = () => suite()?.kind === 'benchmark';
  const characterAllowed = () => !!suite() && (suite()!.requires_character || suite()!.allows_character);
  const running = () => active()?.status === 'running';
  const completedRuns = createMemo(() => runs().filter(row => row.status === 'completed'));
  const latest = createMemo(() => completedRuns()[0] ?? runs()[0]);
  const latestIsOlderSuccess = createMemo(() => {
    const shown = latest();
    if (!shown || shown.status !== 'completed') return false;
    const currentActive = active();
    if (
      currentActive &&
      (currentActive.status === 'failed' || currentActive.status === 'cancelled') &&
      currentActive.run_id !== shown.run_id
    ) {
      return true;
    }
    const newest = runs()[0];
    return Boolean(newest && newest.status === 'failed' && newest.run_id !== shown.run_id);
  });
  const maxSpeed = createMemo(() =>
    Math.max(1, ...completedRuns().map(row => row.tokens_per_second ?? 0)),
  );
  const maxVram = createMemo(() =>
    Math.max(1, ...completedRuns().map(row => row.vram_gb ?? 0)),
  );
  const maxTtft = createMemo(() =>
    Math.max(0.01, ...completedRuns().map(row => row.ttft_seconds ?? 0)),
  );
  const maxLoad = createMemo(() =>
    Math.max(0.1, ...completedRuns().map(row => row.load_seconds ?? 0)),
  );

  const [request, setRequest] = createSignal('');
  const [asking, setAsking] = createSignal(false);
  const controls = [
    { key: 'temperature', read: temperature, write: setTemperature, min: 0, max: 2, step: 0.01 },
    { key: 'top_p', read: topP, write: setTopP, min: 0, max: 1, step: 0.01 },
    { key: 'top_k', read: topK, write: setTopK, min: 0, max: 1000, step: 1 },
    { key: 'max_tokens', read: maxTokens, write: setMaxTokens, min: 1, max: 16384, step: 1 },
  ] as const;

  const snapshot = () => ({
    suite_id: suiteId(),
    model_id: modelId(),
    character_slug: characterSlug(),
    prompt_engine: promptEngine(),
    turns: turns().map(turn => turn.text),
    temperature: temperature(),
    top_p: topP(),
    top_k: topK(),
    max_tokens: maxTokens(),
    thinking: thinking(),
  });
  type Draft = ReturnType<typeof snapshot>;
  type Key = keyof Draft;
  const [previous, setPrevious] = createSignal<Draft>();
  const [changed, setChanged] = createSignal<Key[]>([]);
  let edited = false;

  const mark = (key: Key) => (changed().includes(key) ? styles.agent : '');
  const manual = (key: Key) => {
    edited = true;
    setChanged(keys => keys.filter(item => item !== key));
  };
  const names: Partial<Record<Key, string>> = {
    suite_id: 'ベンチ種類',
    character_slug: 'キャラクター',
    model_id: 'モデル',
    prompt_engine: 'プロンプト',
    turns: '発言',
  };

  function describe(key: Key, draft: Draft) {
    const value = draft[key];
    if (Array.isArray(value)) return value.length + 'ターン ' + value.join(' / ');
    if (key === 'suite_id') return options()?.suites.find(row => row.id === value)?.label;
    if (key === 'model_id') {
      const registered = options()?.models.find(row => row.id === value);
      if (registered) return registered.label;
      const tried = triedCustomEntries().find(item => item.value === value);
      if (tried) return tried.displayLabel;
      return '未登録GGUF';
    }
    if (key === 'character_slug') {
      const found = options()?.characters.find(row => row.slug === value);
      return found ? formatCharacterOptionLabel(found) : '指定しない';
    }
    if (key === 'prompt_engine') return formatPromptEngineLabel(String(value));
    return value || '既定';
  }

  function apply(draft: Draft) {
    setSuiteId(draft.suite_id);
    setModelId(draft.model_id);
    setCharacterSlug(draft.character_slug);
    setPromptEngine(draft.prompt_engine);
    setTurns(draft.turns.map(text => ({ text })));
    setTurnRevision(value => value + 1);
    for (const field of controls) field.write(String(draft[field.key]));
    setThinking(draft.thinking);
  }

  function isActiveLine(turn: { text: string }) {
    void turnRevision();
    const script = suite();
    const text = turn.text.trim();
    return script?.active_turns?.some(index => {
      const line = script.default_turns[index - 1];
      if (!line) return false;
      const [prefix, suffix] = line.split('{name}');
      return suffix === undefined
        ? line === text
        : text.startsWith(prefix!) && text.endsWith(suffix) && text.length > prefix!.length + suffix.length;
    });
  }

  function resize(list: string[], count: number, defaults: string[]) {
    return Array.from({ length: count }, (_, index) => list[index] ?? defaults[index] ?? '');
  }

  async function ask() {
    if (!request().trim() || asking() || running()) return;
    setAsking(true);
    showError('');
    showNotice('');
    const before = snapshot();
    const currentPayload = {
      ...before,
      model_id: isAnyCustomModel() ? CUSTOM_MODEL : before.model_id,
      turns: before.turns.length,
    };
    try {
      const patch = await api<Partial<Draft> & { turn_count?: number }>(
        '/api/model-lab/suggest',
        json('POST', { request: request(), current: currentPayload }),
      );
      const next = { ...before, ...patch };
      const target = options()!.suites.find(row => row.id === next.suite_id);
      if (!target) throw new Error('指定されたベンチ種類が見つかりません。');
      if (target.requires_character && !next.character_slug) {
        next.character_slug = pickDefaultCharacter(options()!.characters)?.slug ?? '';
      }
      if (!patch.turns && next.suite_id !== before.suite_id) next.turns = target.default_turns;
      if (patch.turn_count) {
        if (target.kind === 'benchmark' || patch.turn_count > Math.max(next.turns.length, target.default_turns.length)) {
          throw new Error('指定のターン数に必要な発言がありません。カスタムで発言も指定してください。');
        }
        next.turns = resize(next.turns, patch.turn_count, target.default_turns);
      }
      for (const field of controls) next[field.key] = String(next[field.key]);
      const diff = (Object.keys(before) as Key[]).filter(
        key => JSON.stringify(before[key]) !== JSON.stringify(next[key]),
      );
      if (!diff.length) {
        showNotice('変更はありません。');
        return;
      }
      setPrevious(before);
      setChanged(diff);
      apply(next);
      // 詳細項目が変わった場合は確認できるよう展開する。
      if (diff.some(key => !['model_id', 'character_slug', 'suite_id'].includes(key))) {
        setDetailsOpen(true);
      }
      setRequest('');
    } catch (reason) {
      showError(message(reason));
    } finally {
      setAsking(false);
    }
  }

  function clearCustomFields() {
    setCustomPath('');
    setCustomContext('');
    setCustomGpuLayers('');
    setCustomRuntime('');
    setCustomVram('');
  }

  function applyTriedCustom(entry: CustomModelOption) {
    setCustomPath(entry.model_path ?? '');
    setCustomContext(entry.context_size != null ? String(entry.context_size) : '');
    setCustomGpuLayers(entry.gpu_layers != null ? String(entry.gpu_layers) : '');
    setCustomRuntime(entry.runtime_profile_id ?? '');
    setCustomVram(entry.required_vram_gb != null ? String(entry.required_vram_gb) : '');
  }

  function selectModelValue(value: string) {
    const wasTried = isTriedCustom();
    setModelId(value);
    const tried = triedCustomEntries().find(item => item.value === value);
    if (tried) {
      applyTriedCustom(tried.entry);
    } else if (value === CUSTOM_MODEL && wasTried) {
      clearCustomFields();
    }
  }

  function findTriedCustomInOptions(opts: Options, path: string) {
    const list = opts.custom_models ?? [];
    const seen = new Set<string>();
    for (let index = 0; index < list.length; index++) {
      const entry = list[index]!;
      let value = TRIED_CUSTOM_PREFIX + (normalizeModelPath(entry.model_path) || entry.last_run_id || String(index));
      if (seen.has(value)) value = `${value}#${index}`;
      seen.add(value);
      if (sameModelPath(entry.model_path, path)) return { value, entry };
    }
    return undefined;
  }

  function restore(run: RunDetail, opts: Options) {
    const custom = run.model_choice?.custom;
    const id = run.model_choice?.id ?? run.model?.id ?? '';
    const known = Boolean(id && opts.models.some(row => row.id === id));
    const path = custom?.model_path ?? run.model?.model_path ?? '';
    const isCustomRecord = Boolean(
      custom || (!run.model_choice && (!id || id.startsWith('lab-')) && path),
    );

    let nextModelId = '';
    let missingModelLabel = '';

    if (isCustomRecord && path) {
      const matched = findTriedCustomInOptions(opts, path);
      if (matched) {
        nextModelId = matched.value;
        setCustomPath(custom?.model_path ?? matched.entry.model_path ?? path);
        setCustomContext(
          custom?.context_size != null
            ? String(custom.context_size)
            : matched.entry.context_size != null
              ? String(matched.entry.context_size)
              : '',
        );
        setCustomGpuLayers(
          custom?.gpu_layers != null
            ? String(custom.gpu_layers)
            : matched.entry.gpu_layers != null
              ? String(matched.entry.gpu_layers)
              : '',
        );
        setCustomRuntime(custom?.runtime_profile_id ?? matched.entry.runtime_profile_id ?? '');
        setCustomVram(
          run.required_vram_gb != null
            ? String(run.required_vram_gb)
            : matched.entry.required_vram_gb != null
              ? String(matched.entry.required_vram_gb)
              : '',
        );
      } else {
        nextModelId = CUSTOM_MODEL;
        setCustomPath(path);
        setCustomContext(custom?.context_size != null ? String(custom.context_size) : '');
        setCustomGpuLayers(custom?.gpu_layers != null ? String(custom.gpu_layers) : '');
        setCustomRuntime(custom?.runtime_profile_id ?? '');
        setCustomVram(run.required_vram_gb != null ? String(run.required_vram_gb) : '');
      }
    } else if (!isCustomRecord && known) {
      nextModelId = id;
      clearCustomFields();
    } else {
      nextModelId = '';
      clearCustomFields();
      missingModelLabel = run.model?.label || id;
    }

    setSystemPrompt(run.prompt_engine === 'custom' ? run.system_prompt : '');
    const draft = snapshot();
    for (const field of controls) draft[field.key] = String(run.generation[field.key] ?? '');
    const slug = run.character?.slug ?? '';
    const targetSuite = opts.suites.find(row => row.id === (run.suite?.id ?? ''));
    const restoredTurns = run.turns.length
      ? run.turns.map(turn => turn.user)
      : (targetSuite?.default_turns ?? []);
    apply({
      ...draft,
      suite_id: run.suite?.id ?? '',
      model_id: nextModelId,
      character_slug: opts.characters.some(row => row.slug === slug) ? slug : '',
      prompt_engine: run.prompt_engine === 'vellium' ? 'vellium' : 'classic',
      turns: restoredTurns,
      thinking: String(run.generation.thinking ?? 'default'),
    });
    if (!nextModelId) {
      showNotice(
        missingModelLabel
          ? `実行時の設定を読み込みましたが、「${missingModelLabel}」は現在の一覧にないためモデルを選び直してください。`
          : '実行時の設定を読み込みましたが、当時のモデルは現在の一覧にないため選び直してください。',
      );
    } else {
      showNotice('実行時の設定を読み込みました。');
    }
  }

  function lastMeasurement(id: string) {
    const last = completedRuns().find(run => run.model_id === id && run.tokens_per_second != null);
    return last ? `前回 ${fmtMetric(last.tokens_per_second, 1, ' tok/s')}` : '';
  }

  function lastCustomMeasurement(entry: CustomModelOption) {
    const list = completedRuns();
    const byRun = entry.last_run_id
      ? list.find(run => run.run_id === entry.last_run_id && run.tokens_per_second != null)
      : undefined;
    const matched =
      byRun ??
      (entry.model_path
        ? list.find(run => sameModelPath(run.custom_path, entry.model_path) && run.tokens_per_second != null)
        : undefined);
    return matched ? `前回 ${fmtMetric(matched.tokens_per_second, 1, ' tok/s')}` : '';
  }

  function chooseSuite(next: SuiteOption, data = options()) {
    setSuiteId(next.id);
    setTurns(next.default_turns.map(text => ({ text })));
    setTurnRevision(value => value + 1);
    if (next.requires_character && !characterSlug() && data) {
      const preferred = pickDefaultCharacter(data.characters);
      if (preferred) setCharacterSlug(preferred.slug);
    }
  }

  function applyDefaults(data: Options) {
    if (!suiteId() && data.suites[0]) chooseSuite(data.suites[0], data);
    if (!modelId()) {
      const first = data.models.find(row => !row.disabled_by && row.resident) ?? data.models.find(row => !row.disabled_by);
      if (first) setModelId(first.id);
    }
    if (!characterSlug()) {
      const preferred = pickDefaultCharacter(data.characters);
      if (preferred) setCharacterSlug(preferred.slug);
    }
    if (!data.prompt_engines.some(row => row.id === promptEngine()) && data.prompt_engines[0]) {
      setPromptEngine(data.prompt_engines[0].id);
    }
  }

  async function loadAll(signal?: AbortSignal) {
    const init = signal ? { signal } : {};
    setLoading(true);
    setLoadError('');
    try {
      const [opts, history, current] = await Promise.all([
        api<Options>('/api/model-lab/options', init),
        api<{ runs: RunSummary[] }>('/api/model-lab/runs', init),
        api<{ run: ActiveRun | null }>('/api/model-lab/active', init),
      ]);
      if (signal?.aborted) return;
      setOptions(opts);
      applyDefaults(opts);
      setRuns(history.runs ?? []);
      setActive(current.run);
    } catch (reason) {
      if (!signal?.aborted) setLoadError(message(reason));
    } finally {
      if (!signal?.aborted) setLoading(false);
    }
  }

  async function refreshRunsAndOptions() {
    try {
      const [opts, history] = await Promise.all([
        api<Options>('/api/model-lab/options'),
        api<{ runs: RunSummary[] }>('/api/model-lab/runs'),
      ]);
      setOptions(opts);
      setRuns(history.runs ?? []);
    } catch {
      /* 進捗表示を優先し、次の更新で拾う */
    }
  }

  let wasRunning = false;
  let loaded = false;
  let polling = false;

  async function pollActive() {
    try {
      const current = await api<{ run: ActiveRun | null }>('/api/model-lab/active');
      const was = wasRunning;
      wasRunning = current.run?.status === 'running';
      setActive(current.run);
      if (was && !wasRunning && current.run) {
        await refreshRunsAndOptions();
        setRunsRevision(value => value + 1);
        const status: 'done' | 'failed' | 'cancelled' =
          current.run.status === 'done'
            ? 'done'
            : current.run.status === 'cancelled'
              ? 'cancelled'
              : 'failed';
        showNotice(
          status === 'done'
            ? '試験結果を確認できます。'
            : status === 'cancelled'
              ? '試験を中止しました。'
              : '試験が失敗しました。',
        );
        if (view() !== 'run') {
          setFinishedNotice({
            runId: current.run.run_id,
            status,
            detail: current.run.error,
          });
        }
      }
    } catch {
      /* 一時的な取得失敗では画面を壊さない */
    }
  }

  onSettled(() => {
    const controller = new AbortController();
    void loadAll(controller.signal).then(() => {
      loaded = true;
      wasRunning = running();
    });
    const timer = window.setInterval(() => {
      if (!loaded || polling || document.hidden || !(running() || view() === 'run' || view() === 'result' || view() === 'compare')) return;
      polling = true;
      void pollActive().finally(() => {
        polling = false;
      });
    }, 2000);
    return () => {
      controller.abort();
      window.clearInterval(timer);
    };
  });

  const ready = createMemo(() => !loading() && !!options());
  let appliedRunId = '';
  createEffect(
    () => ({ id: props.route.id, sub: props.route.sub, ready: ready() }),
    ({ id, sub, ready }) => {
      if (id === 'result' && sub) {
        setFocusRunId(sub);
        return;
      }
      if (!ready || id !== 'run' || !sub || sub === appliedRunId) return;
      if (!runs().some(run => run.run_id === sub)) return;
      if ((running() || edited) && !confirm('現在の試験条件を過去の実行条件で上書きしますか？')) return;
      appliedRunId = sub;
      const previousDraft = JSON.stringify(snapshot());
      const controller = new AbortController();
      void api<RunDetail>('/api/model-lab/runs/' + encodeURIComponent(sub), { signal: controller.signal })
        .then(run => {
          if (controller.signal.aborted) return;
          if (
            previousDraft !== JSON.stringify(snapshot()) &&
            !confirm('読み込み中に変更した試験条件を上書きしますか？')
          ) {
            return;
          }
          restore(run, options()!);
          edited = false;
          setChanged([]);
          setPrevious(undefined);
        })
        .catch(reason => {
          if (!controller.signal.aborted) showError(message(reason));
        });
      return () => controller.abort();
    },
  );

  function generationPayload() {
    const generation: Record<string, number | string> = {};
    const num = (key: string, value: string) => {
      if (value.trim() !== '' && Number.isFinite(Number(value))) generation[key] = Number(value);
    };
    num('temperature', temperature());
    num('top_p', topP());
    num('top_k', topK());
    num('max_tokens', maxTokens());
    if (thinking() !== 'default') generation.thinking = thinking();
    return generation;
  }

  const canStart = createMemo(() => {
    void turnRevision();
    if (asking() || !suite() || running() || starting() || !props.online || vramWarning()) return false;
    if (selectedRemote()) {
      if (selectedRemote()!.disabled_by) return false;
    } else if (selectedHf()) {
      // HF GGUF is downloaded and registered on run
    } else {
      if (options()?.disabled_by || model()?.disabled_by) return false;
      if (isAnyCustomModel() ? !customPath().trim() : !modelId()) return false;
    }
    if (suite()!.requires_character && !characterSlug()) return false;
    if (!isBenchmark() && (!turns().length || turns().some(turn => !turn.text.trim()))) return false;
    return true;
  });

  async function start() {
    if (!canStart()) return;
    showError('');
    showNotice('');
    setFinishedNotice(null);
    setStarting(true);
    try {
      const hfChoice = selectedHf();
      const remoteChoice = selectedRemote();
      const custom = isAnyCustomModel();
      const body: Record<string, unknown> = {
        suite_id: suiteId(),
        model: hfChoice
          ? {
              hf: {
                repo_id: hfChoice.repo_id,
                filename: hfChoice.file.filename,
                files: hfChoice.file.files,
                required_vram_gb: hfChoice.file.required_vram_gb,
              },
            }
          : remoteChoice
            ? {
                remote: {
                  provider: remoteChoice.provider,
                  model: remoteChoice.model,
                  label: remoteChoice.label,
                  tier: remoteChoice.tier,
                },
              }
            : custom
              ? {
                  custom: {
                    model_path: customPath().trim(),
                    ...(customContext().trim() ? { context_size: Number(customContext()) } : {}),
                    ...(customGpuLayers().trim() ? { gpu_layers: Number(customGpuLayers()) } : {}),
                    ...(customRuntime().trim() ? { runtime_profile_id: customRuntime().trim() } : {}),
                  },
                }
              : { id: modelId() },
        required_vram_gb: hfChoice
          ? hfChoice.file.required_vram_gb
          : remoteChoice
            ? null
            : custom
              ? customVram().trim()
                ? Number(customVram())
                : null
              : model()?.required_vram_gb ?? null,
      };
      if (!isBenchmark()) {
        if (characterAllowed() && characterSlug()) {
          body.character_slug = characterSlug();
          body.prompt_engine = promptEngine();
        }
        if (suite()!.allows_system_prompt && systemPrompt().trim()) {
          body.system_prompt = systemPrompt();
        }
        body.turns = turns()
          .map(turn => turn.text)
          .filter(text => text.trim());
        body.generation = generationPayload();
      }
      const result = await api<{ run: ActiveRun }>('/api/model-lab/runs', json('POST', body));
      wasRunning = true;
      setActive(result.run);
      showNotice('試験を開始しました。');
    } catch (reason) {
      showError(message(reason));
    } finally {
      setStarting(false);
    }
  }

  async function cancel() {
    if (cancelling()) return;
    setCancelling(true);
    showError('');
    try {
      const result = await api<{ cancelled: boolean }>('/api/model-lab/active/cancel', json('POST', {}));
      showNotice(result.cancelled ? '中止を要求しました。' : '終了処理に入りました。');
      await pollActive();
    } catch (reason) {
      showError(message(reason));
    } finally {
      setCancelling(false);
    }
  }

  async function recordAgain(runId: string) {
    if (recording()) return;
    setRecording(runId);
    showError('');
    try {
      await api('/api/model-lab/runs/' + encodeURIComponent(runId) + '/record', json('POST', {}));
      showNotice('Docsへ記録しました。');
      await refreshRunsAndOptions();
    } catch (reason) {
      showError(message(reason));
    } finally {
      setRecording('');
    }
  }

  function openTab(next: LabView, runId?: string) {
    if (runId) setFocusRunId(runId);
    if (next === 'run') {
      setFinishedNotice(null);
      props.navigate('model-lab');
    } else {
      props.navigate('model-lab', next, runId);
    }
  }

  createEffect(() => view(), current => {
    if (current === 'run' && scrollToActiveOnRun) {
      scrollToActiveOnRun = false;
      queueMicrotask(() => {
        activeCardEl?.scrollIntoView?.({ block: 'nearest' });
      });
    }
  });

  const runningSummary = createMemo(() => {
    const run = active();
    if (!run || run.status !== 'running') return '';
    if (run.turn_total > 0) return `実行中 ターン ${run.turns.length}/${run.turn_total}`;
    return `実行中（${formatStageLabel(run.stage)}）`;
  });

  const defaultValueLabel = (key: string) => {
    const value = model()?.sampling_defaults[key] ?? suite()?.generation_defaults[key];
    return value == null ? '既定値' : `既定: ${value}`;
  };

  // 3つの主プルダウン用の選択肢（生の識別子やランタイムIDを主表示に出さない）
  const modelChoices = createMemo<ComboOption[]>(() => {
    const list = options()?.models ?? [];
    const items: ComboOption[] = [];
    for (const entry of hfEntries()) {
      const sizeGb = entry.file.size_bytes > 0 ? `${(entry.file.size_bytes / 1024 ** 3).toFixed(2)} GB` : null;
      const detailParts = [
        entry.file.quant,
        sizeGb,
        entry.file.required_vram_gb != null ? `VRAM ${entry.file.required_vram_gb.toFixed(1)} GB` : null,
        entry.file.fits_vram === true ? '空きVRAM内' : entry.file.fits_vram === false ? 'VRAM超過' : null,
      ].filter(Boolean);
      items.push({
        value: entry.value,
        label: entry.file.label,
        group: `Hugging Face: ${entry.repo_id}`,
        detail: detailParts.join(' ・ ') || undefined,
        alwaysMatch: true,
      });
    }
    for (const row of list.filter(row => !row.disabled_by || row.id === modelId())) {
      const detailParts = [
        row.resident ? '常駐中' : null,
        row.required_vram_gb != null ? `必要VRAM ${row.required_vram_gb.toFixed(1)} GB` : null,
        lastMeasurement(row.id) || null,
      ].filter(Boolean);
      items.push({
        value: row.id,
        label: modelLabel(row.label, row.disabled_by),
        group: '登録済みモデル',
        detail: detailParts.join(' ・ ') || undefined,
      });
    }
    for (const row of (options()?.remote_models ?? []).filter(row => !row.disabled_by || row.id === modelId())) {
      const detailParts = [
        row.tier === 'free' ? '無料枠' : 'API',
        row.provider,
        lastMeasurement(row.id) || null,
      ].filter(Boolean);
      items.push({
        value: row.id,
        label: modelLabel(row.label, row.disabled_by),
        group: 'API・無料枠',
        detail: detailParts.join(' ・ ') || undefined,
      });
    }
    const disabled = options()?.disabled_by;
    for (const item of triedCustomEntries()) {
      if (disabled && item.value !== modelId()) continue;
      const detailParts = [
        item.entry.required_vram_gb != null ? `必要VRAM ${item.entry.required_vram_gb.toFixed(1)} GB` : null,
        lastCustomMeasurement(item.entry) || null,
      ].filter(Boolean);
      items.push({
        value: item.value,
        label: modelLabel(item.displayLabel, disabled),
        group: '前に試したモデル',
        detail: detailParts.join(' ・ ') || undefined,
      });
    }
    if (!disabled || modelId() === CUSTOM_MODEL) items.push({
      value: CUSTOM_MODEL,
      label: modelLabel('未登録GGUFを直接指定', disabled),
      group: '手動指定',
    });
    return items;
  });

  const characterChoices = createMemo<ComboOption[]>(() => {
    if (!characterAllowed()) return [];
    const list = options()?.characters ?? [];
    const items: ComboOption[] = [];
    if (!suite()?.requires_character) {
      items.push({ value: '', label: '指定しない' });
    }
    for (const row of list) {
      items.push({
        value: row.slug,
        label: formatCharacterOptionLabel(row),
        detail: formatCharacterOptionDetail(row),
      });
    }
    return items;
  });

  const suiteChoices = createMemo<ChoiceOption[]>(() =>
    (options()?.suites ?? []).map(row => ({
      value: row.id,
      label: row.label,
    })),
  );

  const engineChoices = createMemo<ChoiceOption[]>(() =>
    (options()?.prompt_engines ?? []).map(row => ({
      value: row.id,
      label: formatPromptEngineLabel(row.id, row.label),
    })),
  );

  const thinkingChoices: readonly ChoiceOption[] = [
    { value: 'default', label: '既定' },
    { value: 'on', label: '有効' },
    { value: 'off', label: '無効' },
  ];

  const detailsSummaryText = createMemo(() => {
    void turnRevision();
    if (isAnyCustomModel() && isBenchmark()) return 'GGUF詳細設定';
    if (isBenchmark()) return '固定条件';
    const parts = [
      formatPromptEngineLabel(promptEngine()) + 'プロンプト',
      `${turns().length}ターン`,
    ];
    if (systemPrompt().trim()) parts.push('カスタム指示あり');
    if (temperature() || topP() || topK() || maxTokens() || thinking() !== 'default') {
      parts.push('生成条件を変更済み');
    } else {
      parts.push('既定の生成条件');
    }
    return parts.join(' ・ ');
  });

  const vramWarning = createMemo(() => {
    if (selectedRemote()) return false;
    const free = options()?.free_vram_gb;
    if (free == null) return false;
    const hf = selectedHf();
    if (hf) {
      return hf.file.fits_vram === false;
    }
    const selected = model();
    if (selected) {
      if (selected.resident || selected.required_vram_gb == null) return false;
      return selected.required_vram_gb > free;
    }
    if (isAnyCustomModel()) {
      const parsed = customVram().trim() ? Number(customVram()) : selectedTriedCustom()?.entry.required_vram_gb;
      return parsed != null && Number.isFinite(parsed) && parsed > free;
    }
    return false;
  });

  const activeBadge = (run: ActiveRun) => {
    if (run.status === 'running') return { label: formatStageLabel(run.stage), tone: 'running' as const };
    if (run.status === 'failed') return { label: '失敗', tone: 'failed' as const };
    if (run.status === 'cancelled') return { label: '中止', tone: 'cancelled' as const };
    return { label: '完了', tone: 'done' as const };
  };

  const progressRatio = createMemo<number | null>(() => {
    const run = active();
    if (!run || run.turn_total <= 0) return run?.status === 'done' ? 100 : null;
    return Math.min(100, Math.max(0, Math.round((run.turns.length / run.turn_total) * 100)));
  });

  return (
    <main class={styles.page} aria-label="モデルラボ">
      <RefreshOnReturn blocked={starting() || cancelling() || !!recording()} run={() => void refreshRunsAndOptions()} />
      <header class={styles.header}>
        <div class={styles.titleGroup}>
          <button
            type="button"
            class={styles.backLink}
            onClick={() => props.navigate('settings', 'model-lab')}
          >
            <Icon name="back" />
            設定へ戻る
          </button>
          <h1>モデルラボ</h1>
          <Show when={options()?.free_vram_gb != null}>
            <span class={styles.vramPill}>
              空きVRAM <strong>{fmtMetric(options()!.free_vram_gb, 1, ' GB')}</strong>
            </span>
          </Show>
        </div>
        <div class={styles.headerRight}>
          <Show when={running() && view() !== 'run'}>
            <button
              type="button"
              class={styles.runningPill}
              data-motion="enter"
              onClick={() => {
                scrollToActiveOnRun = true;
                openTab('run');
              }}
            >
              <span class={styles.spinner} data-motion="spin" aria-hidden="true" />
              <span>{runningSummary()}</span>
            </button>
          </Show>
          <nav class={styles.tabs} aria-label="モデルラボの表示切替">
            <button
              type="button"
              aria-pressed={view() === 'run' ? 'true' : 'false'}
              onClick={() => openTab('run')}
            >
              実行
            </button>
            <button
              type="button"
              aria-pressed={view() === 'result' ? 'true' : 'false'}
              onClick={() => openTab('result')}
            >
              実行結果
              <Show when={runs().length > 0}>
                <span class={styles.countBadge}>{runs().length}</span>
              </Show>
            </button>
            <button
              type="button"
              aria-pressed={view() === 'compare' ? 'true' : 'false'}
              onClick={() => openTab('compare')}
            >
              モデル比較
            </button>
          </nav>
        </div>
      </header>

      <div class={styles.workspace}>
        <Show when={view() !== 'run' ? finishedNotice() : null} keyed>
          {banner => (
            <div
              class={[styles.topNotice, banner.status === 'failed' ? styles.topNoticeError : '']}
              role={banner.status === 'failed' ? 'alert' : 'status'}
              data-motion="enter"
            >
              <span class={styles.topNoticeText}>
                {banner.status === 'done'
                  ? '試験結果を確認できます。'
                  : banner.status === 'cancelled'
                    ? '試験を中止しました。'
                    : `試験が失敗しました。${banner.detail ? '（' + banner.detail + '）' : ''}`}
              </span>
              <div class={styles.topNoticeActions}>
                <Show when={banner.status === 'done'}>
                  <button
                    type="button"
                    class="primary"
                    onClick={() => {
                      const id = banner.runId;
                      setFinishedNotice(null);
                      openTab('result', id);
                    }}
                  >
                    結果を見る
                  </button>
                </Show>
                <Show when={banner.status === 'failed'}>
                  <button
                    type="button"
                    class="outline"
                    onClick={() => {
                      scrollToActiveOnRun = true;
                      setFinishedNotice(null);
                      openTab('run');
                    }}
                  >
                    詳細を確認
                  </button>
                </Show>
                <button
                  type="button"
                  class="icon"
                  aria-label="通知を閉じる"
                  onClick={() => setFinishedNotice(null)}
                >
                  <Icon name="close" />
                </button>
              </div>
            </div>
          )}
        </Show>
        <Show
          when={view() === 'run'}
          fallback={
            <div class={styles.fullWorkspace} data-motion="reveal">
              <Benchmark
                screen={props}
                view={view()}
                embedded
                initialRunId={focusRunId()}
                refreshKey={runsRevision()}
                onSelectRun={id => openTab('result', id)}
                back={() => openTab('run')}
                repeat={run => {
                  const opts = options();
                  if (!opts) {
                    props.navigate('model-lab', 'run', run.run_id);
                    return;
                  }
                  restore(run, opts);
                  setChanged([]);
                  setPrevious(undefined);
                  openTab('run');
                }}
              />
            </div>
          }
        >
          <div class={styles.runLayout}>
            <Switch>
              <Match when={loading()}>
                <section class={styles.skeleton} aria-busy="true" aria-label="モデルラボを読み込み中">
                  <p role="status" class="muted">モデルラボを読み込み中…</p>
                  <div class={styles.skeletonRow}>
                    <div class={styles.skeletonBar} />
                    <div class={styles.skeletonBar} />
                    <div class={styles.skeletonBar} />
                    <div class={styles.skeletonBar} />
                  </div>
                </section>
              </Match>
              <Match when={loadError()}>
                <div class={styles.errorBar} role="alert">
                  {loadError()}
                </div>
                <div>
                  <button type="button" class="outline" onClick={() => void loadAll()}>
                    再試行
                  </button>
                </div>
              </Match>
              <Match when={options()}>
                <div class={styles.fields} data-motion="reveal">
                  {/* 主役: モデル・キャラクター・ベンチ種類の3プルダウンと実行ボタン */}
                  <section
                    aria-label="試験を実行"
                    class={styles.heroCard}
                    onInput={() => {
                      edited = true;
                    }}
                    onChange={() => {
                      edited = true;
                    }}
                  >
                    <div class={styles.heroHeader}>
                      <h2>試験条件</h2>
                      <Show
                        when={model()}
                        fallback={
                          <Show when={selectedTriedCustom()}>
                            {tried => (
                              <span class={styles.modelStatus}>
                                前に試したモデル
                                {tried().entry.required_vram_gb != null
                                  ? ` ・ 必要VRAM ${tried().entry.required_vram_gb!.toFixed(1)} GB`
                                  : ''}
                              </span>
                            )}
                          </Show>
                        }
                      >
                        {row => (
                          <span class={styles.modelStatus}>
                            {row().resident ? '常駐中' : '未常駐'}
                            {row().required_vram_gb != null
                              ? ` ・ 必要VRAM ${row().required_vram_gb!.toFixed(1)} GB`
                              : ''}
                          </span>
                        )}
                      </Show>
                    </div>

                    <fieldset disabled={asking() || running() || starting()} class={styles.fields}>
                      <div class={styles.primaryBar}>
                        <div class={[styles.field, mark('model_id')]}>
                          <span class={styles.fieldLabel}>モデル</span>
                          <ComboBox
                            label="モデル"
                            value={modelId()}
                            options={modelChoices()}
                            placeholder="モデルを選択 / HF URL"
                            searchPlaceholder="モデル名 / Hugging Face URL"
                            queryBusy={hfLoading()}
                            queryError={hfError()}
                            onQueryChange={handleModelQueryChange}
                            class={styles.comboTrigger}
                            disabled={asking() || running() || starting()}
                            change={value => {
                              selectModelValue(value);
                              manual('model_id');
                            }}
                          />
                        </div>

                        <div class={[styles.field, mark('character_slug')]}>
                          <span class={styles.fieldLabel}>
                            キャラクター{suite()?.requires_character ? '' : '（任意）'}
                          </span>
                          <ComboBox
                            label="キャラクター"
                            value={characterAllowed() ? characterSlug() : ''}
                            options={characterChoices()}
                            placeholder={characterAllowed() ? 'キャラクターを選択' : 'このベンチでは不使用'}
                            class={styles.comboTrigger}
                            disabled={asking() || running() || starting() || isBenchmark() || !characterAllowed()}
                            change={value => {
                              setCharacterSlug(value);
                              manual('character_slug');
                            }}
                          />
                        </div>

                        <div class={[styles.field, mark('suite_id')]}>
                          <span class={styles.fieldLabel}>ベンチ種類</span>
                          <Choice
                            label="ベンチ種類"
                            value={suiteId()}
                            options={suiteChoices()}
                            placeholder="ベンチ種類を選択"
                            class={styles.choiceTrigger}
                            disabled={asking() || running() || starting()}
                            onChange={value => {
                              const next = options()!.suites.find(row => row.id === value);
                              if (next) {
                                chooseSuite(next);
                                manual('suite_id');
                                manual('turns');
                              }
                            }}
                          />
                        </div>

                        <div class={styles.runActions}>
                          <button
                            type="button"
                            class={['primary', styles.runButton]}
                            disabled={!canStart()}
                            onClick={() => void start()}
                          >
                            <Show when={starting() || running()}>
                              <span class={styles.spinner} data-motion="spin" aria-hidden="true" />
                            </Show>
                            {starting() ? '開始中…' : running() ? '実行中' : '試験を実行'}
                          </button>
                          <Show when={running()}>
                            <button
                              type="button"
                              class={styles.cancelButton}
                              disabled={cancelling() || !props.online || active()?.stage === 'recording'}
                              onClick={() => void cancel()}
                            >
                              {cancelling() ? '中止中…' : '中止'}
                            </button>
                          </Show>
                        </div>
                      </div>

                      <Show when={vramWarning()}>
                        <div class={styles.metaRow}>
                          <span class={styles.vramWarn}>
                            空きVRAM超過
                          </span>
                        </div>
                      </Show>

                      <Show when={modelId() === CUSTOM_MODEL}>
                        <div class={styles.inlineCustomPath} data-motion="enter">
                          <label>
                            GGUFファイルのパス
                            <input
                              aria-label="GGUFファイルのパス"
                              value={customPath()}
                              disabled={running()}
                              onInput={event => setCustomPath(event.currentTarget.value)}
                            />
                          </label>
                        </div>
                      </Show>
                    </fieldset>

                    {/* 詳細設定（既定は折りたたみ。開いた時だけ中身を出す） */}
                    <details
                      class={styles.details}
                      open={detailsOpen()}
                      onToggle={event => setDetailsOpen(event.currentTarget.open)}
                    >
                      <summary class={styles.detailsSummary}>
                        <span class={styles.detailsChevron} aria-hidden="true">
                          <Icon name="chevron" />
                        </span>
                        <span>詳細設定</span>
                        <span class={styles.detailsMeta}>{detailsSummaryText()}</span>
                      </summary>
                      <div class={styles.detailsBody}>
                        <fieldset disabled={asking() || running() || starting()} class={styles.fields}>
                          <Show when={isAnyCustomModel()}>
                            <div class={styles.detailGroup}>
                              <h3>未登録GGUFの起動オプション</h3>
                              <Show when={isTriedCustom()}>
                                <label class={styles.blockField}>
                                  GGUFファイルのパス
                                  <input
                                    aria-label="GGUFファイルのパス"
                                    value={customPath()}
                                    disabled={running()}
                                    onInput={event => setCustomPath(event.currentTarget.value)}
                                  />
                                </label>
                              </Show>
                              <div class={styles.formGrid}>
                                <label>
                                  コンテキスト長（任意）
                                  <input
                                    aria-label="コンテキスト長"
                                    type="number"
                                    min="512"
                                    value={customContext()}
                                    disabled={running()}
                                    onInput={event => setCustomContext(event.currentTarget.value)}
                                  />
                                </label>
                                <label>
                                  GPUレイヤー数（任意）
                                  <input
                                    aria-label="GPUレイヤー数"
                                    type="number"
                                    min="0"
                                    value={customGpuLayers()}
                                    disabled={running()}
                                    onInput={event => setCustomGpuLayers(event.currentTarget.value)}
                                  />
                                </label>
                                <label>
                                  ランタイムプロファイルID（任意）
                                  <input
                                    aria-label="ランタイムプロファイルID"
                                    value={customRuntime()}
                                    disabled={running()}
                                    onInput={event => setCustomRuntime(event.currentTarget.value)}
                                  />
                                </label>
                                <label>
                                  必要VRAM GB（任意）
                                  <input
                                    aria-label="必要VRAM"
                                    type="number"
                                    min="0"
                                    step="0.1"
                                    value={customVram()}
                                    disabled={running()}
                                    onInput={event => setCustomVram(event.currentTarget.value)}
                                  />
                                </label>
                              </div>
                            </div>
                          </Show>

                          <Show
                            when={!isBenchmark()}
                          >
                            <div class={styles.detailGroup}>
                              <h3>プロンプト設定</h3>
                              <div class={styles.formGrid}>
                                <div class={[styles.field, mark('prompt_engine')]}>
                                  <span class={styles.fieldLabel}>プロンプト組み立て</span>
                                  <Choice
                                    label="プロンプト組み立て"
                                    value={promptEngine()}
                                    options={engineChoices()}
                                    class={styles.choiceTrigger}
                                    disabled={running() || !characterAllowed()}
                                    onChange={value => {
                                      setPromptEngine(value);
                                      manual('prompt_engine');
                                    }}
                                  />
                                </div>
                              </div>
                              <Show when={suite()?.allows_system_prompt}>
                                <label class={styles.blockField}>
                                  優先システムプロンプト（任意）
                                  <textarea
                                    aria-label="システムプロンプト"
                                    rows={5}
                                    value={systemPrompt()}
                                    disabled={running()}
                                    onInput={event => setSystemPrompt(event.currentTarget.value)}
                                  />
                                </label>
                              </Show>
                            </div>

                            <div class={[styles.detailGroup, mark('turns')]}>
                              <div class={styles.turnHead}>
                                <h3>送る発言</h3>
                                <label class={styles.turnCount}>
                                  ターン数
                                  <input
                                    type="number"
                                    min="1"
                                    max="40"
                                    value={turns().length}
                                    onChange={event => {
                                      const parsed = Number(event.currentTarget.value);
                                      if (!Number.isFinite(parsed) || !suite()) return;
                                      const count = Math.max(1, Math.min(40, Math.floor(parsed)));
                                      setTurns(
                                        resize(snapshot().turns, count, suite()!.default_turns).map(text => ({
                                          text,
                                        })),
                                      );
                                      manual('turns');
                                    }}
                                  />
                                </label>
                                <button
                                  type="button"
                                  class="outline"
                                  disabled={running() || turns().length >= 40}
                                  onClick={() => {
                                    manual('turns');
                                    setTurns([...turns(), { text: '' }]);
                                  }}
                                >
                                  <Icon name="add" />
                                  ターンを追加
                                </button>
                              </div>
                              <ol class={styles.turnEdit}>
                                <For each={turns()}>
                                  {(turn, index) => (
                                    <li>
                                      <label>
                                        <span>
                                          ターン{index() + 1}
                                          {isActiveLine(turn) ? ' ・ 行為中' : ''}
                                        </span>
                                        <textarea
                                          aria-label={`ターン${index() + 1}`}
                                          rows={2}
                                          disabled={running()}
                                          value={turn.text}
                                          onInput={event => {
                                            turn.text = event.currentTarget.value;
                                            manual('turns');
                                            setTurnRevision(value => value + 1);
                                          }}
                                        />
                                      </label>
                                      <button
                                        type="button"
                                        class="outline"
                                        disabled={running() || turns().length <= 1}
                                        aria-label={`ターン${index() + 1}を削除`}
                                        onClick={() => {
                                          manual('turns');
                                          setTurns(turns().filter((_, at) => at !== index()));
                                          setTurnRevision(value => value + 1);
                                        }}
                                      >
                                        削除
                                      </button>
                                    </li>
                                  )}
                                </For>
                              </ol>
                            </div>

                            <div class={styles.detailGroup}>
                              <div class={styles.presetBar}>
                                <h3>生成条件</h3>
                                <For each={['推奨値', '安定', '創造的']}>
                                  {(name, index) => (
                                    <button
                                      type="button"
                                      class="outline"
                                      onClick={() => {
                                        for (const field of controls) {
                                          field.write('');
                                          manual(field.key);
                                        }
                                        if (index()) {
                                          setTemperature(index() === 1 ? '0.3' : '1');
                                          setTopP(index() === 1 ? '0.85' : '0.95');
                                        }
                                      }}
                                    >
                                      {name}
                                    </button>
                                  )}
                                </For>
                              </div>
                              <div class={styles.formGrid}>
                                <For each={controls}>
                                  {field => (
                                    <div class={[styles.field, mark(field.key)]}>
                                      <label class={styles.fieldLabel} for={`model-lab-gen-${field.key}`}>
                                        {field.key}
                                      </label>
                                      <input
                                        id={`model-lab-gen-${field.key}`}
                                        aria-label={field.key}
                                        type="number"
                                        step={field.step}
                                        min={field.min}
                                        max={field.max}
                                        placeholder={defaultValueLabel(field.key)}
                                        value={field.read()}
                                        onInput={event => {
                                          manual(field.key);
                                          field.write(event.currentTarget.value);
                                        }}
                                      />
                                      <input
                                        type="range"
                                        aria-label={field.key + ' スライダー'}
                                        step={field.step}
                                        min={field.min}
                                        max={field.max}
                                        value={
                                          field.read() !== ''
                                            ? field.read()
                                            : (model()?.sampling_defaults[field.key] ??
                                              suite()?.generation_defaults[field.key] ??
                                              field.min)
                                        }
                                        onInput={event => {
                                          manual(field.key);
                                          field.write(event.currentTarget.value);
                                        }}
                                      />
                                    </div>
                                  )}
                                </For>
                                <div class={[styles.field, mark('thinking')]}>
                                  <span class={styles.fieldLabel}>thinking</span>
                                  <Choice
                                    label="thinking"
                                    value={thinking()}
                                    options={thinkingChoices}
                                    class={styles.choiceTrigger}
                                    disabled={running()}
                                    onChange={value => {
                                      setThinking(value);
                                      manual('thinking');
                                    }}
                                  />
                                </div>
                              </div>
                            </div>
                          </Show>
                        </fieldset>
                      </div>
                    </details>
                  </section>

                  {/* 自然文補助（3プルダウンより控えめに、入力と送信ボタンを隣接） */}
                  <div class={styles.assistBar}>
                    <span class={styles.assistLabel}>自然文で設定を調整</span>
                    <form
                      class={styles.assistForm}
                      onSubmit={event => {
                        event.preventDefault();
                        void ask();
                      }}
                    >
                      <input
                        aria-label="設定を依頼"
                        value={request()}
                        disabled={asking() || running()}
                        onInput={event => setRequest(event.currentTarget.value)}
                      />
                      <button
                        type="submit"
                        class="outline"
                        disabled={asking() || running() || !request().trim() || !props.online}
                      >
                        {asking() ? '設定中…' : '送信'}
                      </button>
                    </form>
                  </div>

                  <Show when={previous()}>
                    {before => (
                      <div class={styles.diffBanner} data-motion="enter">
                        <div class={styles.diffList}>
                          <For each={changed()}>
                            {key => (
                              <div>
                                {names[key] ?? key}: {describe(key, before())} → {describe(key, snapshot())}
                              </div>
                            )}
                          </For>
                        </div>
                        <button
                          type="button"
                          class="outline"
                          disabled={asking() || running()}
                          onClick={() => {
                            apply(before());
                            setChanged([]);
                            setPrevious(undefined);
                          }}
                        >
                          元に戻す
                        </button>
                      </div>
                    )}
                  </Show>

                  <Show when={error()} keyed>
                    {item => (
                      <p class={styles.errorBar} role="alert">
                        {item.text}
                      </p>
                    )}
                  </Show>
                  <Show when={notice()} keyed>
                    {item => (
                      <div class={styles.noticeBar} role="status" data-motion="enter">
                        <span>{item.text}</span>
                        <Show when={active()?.status === 'done'}>
                          <button
                            type="button"
                            class="primary"
                            onClick={() => openTab('result', active()!.run_id)}
                          >
                            この実行の結果を見る
                          </button>
                        </Show>
                      </div>
                    )}
                  </Show>

                  {/* 実行中・直近の実行進捗パネル */}
                  <Show when={active()}>
                    {run => {
                      const badge = () => activeBadge(run());
                      return (
                        <section
                          ref={activeCardEl}
                          class={styles.activeCard}
                          data-status={run().status}
                          aria-label={run().status === 'running' ? '実行中の試験' : '直近の実行'}
                          data-motion="enter"
                        >
                          <div class={styles.activeHead}>
                            <div class={styles.activeTitle}>
                              <span class={styles.statusBadge} data-tone={badge().tone}>
                                <Show when={run().status === 'running'}>
                                  <span class={styles.spinner} data-motion="spin" aria-hidden="true" />
                                </Show>
                                {badge().label}
                              </span>
                              <h3>
                                {run().status === 'running' ? '実行中' : '直近の実行'}: {run().suite_label}
                              </h3>
                            </div>
                            <div class={styles.runActions}>
                              <Show when={run().status === 'running'}>
                                <button
                                  type="button"
                                  class={styles.cancelButton}
                                  disabled={cancelling() || !props.online || run().stage === 'recording'}
                                  onClick={() => void cancel()}
                                >
                                  試験を中止
                                </button>
                              </Show>
                              <Show when={run().status === 'done'}>
                                <button
                                  type="button"
                                  class="primary"
                                  onClick={() => openTab('result', run().run_id)}
                                >
                                  結果画面で確認する
                                </button>
                              </Show>
                              <Show when={run().status === 'failed'}>
                                <button
                                  type="button"
                                  class="outline"
                                  onClick={() => openTab('result', run().run_id)}
                                >
                                  記録を見る
                                </button>
                              </Show>
                            </div>
                          </div>

                          <p class="muted">
                            {run().model_label}
                            <Show when={run().character_label}>
                              {' '}
                              ・ {cleanCharacterLabel(run().character_label)}
                            </Show>
                            <Show when={run().detail}>（{run().detail}）</Show>
                            <Show when={run().turn_total > 0}>
                              {' '}
                              ・ ターン {run().turns.length} / {run().turn_total}
                            </Show>
                          </p>

                          <Show when={progressRatio() != null && run().status !== 'failed' && run().status !== 'cancelled'}>
                            <div class={styles.progressTrack} aria-hidden="true">
                              <div class={styles.progressFill} style={{ width: progressRatio()! + '%' }} />
                            </div>
                          </Show>

                          <Show when={run().error}>
                            <p role="alert">{run().error}</p>
                          </Show>

                          <Show when={run().turns.length > 0}>
                            <ol class={styles.turnList}>
                              <For each={run().turns}>
                                {turn => (
                                  <li>
                                    <p>
                                      <strong>T{turn.index} ユーザー:</strong> {turn.user}
                                    </p>
                                    <p class={styles.output}>
                                      <strong>応答:</strong> {turn.response || '（応答なし）'}
                                    </p>
                                    <Show when={turn.error}>
                                      <p role="alert">{turn.error}</p>
                                    </Show>
                                  </li>
                                )}
                              </For>
                            </ol>
                          </Show>
                        </section>
                      );
                    }}
                  </Show>

                  {/* 直近の計測サマリー（グラフィカルなKPIカードと履歴ショートカット） */}
                  <Show
                    when={runs().length > 0}
                    fallback={
                      <section class={styles.emptyCard} aria-label="最新の結果">
                        <strong>記録なし</strong>
                      </section>
                    }
                  >
                    <section class={styles.summaryCard} aria-label="最新の結果">
                      <div class={styles.summaryHead}>
                        <div class={styles.summaryTitle}>
                          <h2>結果比較</h2>
                        </div>
                        <div class={styles.summaryActions}>
                          <Show when={latest()?.docs_error}>
                            <button
                              type="button"
                              class="outline"
                              disabled={!!recording() || !props.online}
                              onClick={() => void recordAgain(latest()!.run_id)}
                            >
                              Docsへ記録し直す
                            </button>
                          </Show>
                          <button
                            type="button"
                            class="outline"
                            onClick={() => openTab('compare')}
                          >
                            モデル比較
                          </button>
                          <Show when={latest()}>
                            {run => (
                              <button
                                type="button"
                                class={run().status === 'failed' ? 'outline' : 'primary'}
                                onClick={() => openTab('result', run().run_id)}
                              >
                                {run().status === 'failed' ? '記録を見る' : '結果を見る'}
                              </button>
                            )}
                          </Show>
                        </div>
                      </div>
                      <div class={styles.compareTableWrap}>
                        <table class={styles.compareTable}>
                          <thead>
                            <tr>
                              <th>モデル</th>
                              <th>試験</th>
                              <th>生成速度</th>
                              <th>TTFT</th>
                              <th>VRAM</th>
                              <th>ロード / 継続率</th>
                              <th>状態</th>
                            </tr>
                          </thead>
                          <tbody>
                            <For each={runs().slice(0, 12)}>
                              {item => (
                                <tr
                                  onClick={() => openTab('result', item.run_id)}
                                  style={{ cursor: 'pointer' }}
                                >
                                  <td title={modelDisplayName(item, runs())}>
                                    {modelDisplayName(item, runs())}
                                  </td>
                                  <td>
                                    {item.suite_label ?? '—'}
                                    <Show when={item.character_label}>
                                      {' '}・ {cleanCharacterLabel(item.character_label)}
                                    </Show>
                                  </td>
                                  <td>{fmtMetric(item.tokens_per_second, 1, ' tok/s')}</td>
                                  <td>{fmtMetric(item.ttft_seconds, 2, ' 秒')}</td>
                                  <td>{fmtMetric(item.vram_gb, 1, ' GB')}</td>
                                  <td>
                                    {item.continue_rate != null
                                      ? fmtMetric(item.continue_rate, 0, '%')
                                      : fmtMetric(item.load_seconds, 1, ' 秒')}
                                  </td>
                                  <td>
                                    {item.status === 'failed'
                                      ? '失敗'
                                      : item.status === 'completed'
                                        ? '完了'
                                        : item.status}
                                  </td>
                                </tr>
                              )}
                            </For>
                          </tbody>
                        </table>
                      </div>
                    </section>
                  </Show>
                </div>
              </Match>
            </Switch>
          </div>
        </Show>
      </div>
    </main>
  );
}
