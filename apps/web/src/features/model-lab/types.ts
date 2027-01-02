/** モデルラボ（個人版・管理者限定）の共有型と表示整形ヘルパー。 */

import type { DisabledBy } from '../modelAvailability';

export type ModelOption = {
  disabled_by?: DisabledBy;
  id: string;
  label: string;
  runtime: string | null;
  resident: boolean;
  required_vram_gb: number | null;
  sampling_defaults: Record<string, number>;
};

export type CharacterOption = {
  slug: string;
  name: string;
  variant: string;
  recommended: boolean;
  shared: boolean;
  label: string;
};

export type SuiteOption = {
  id: string;
  label: string;
  version: string;
  kind: string;
  requires_character: boolean;
  allows_character: boolean;
  allows_system_prompt: boolean;
  active_turns?: number[];
  default_turns: string[];
  generation_defaults: Record<string, number>;
};

export type CustomModelOption = {
  label: string;
  model_path: string | null;
  context_size: number | null;
  gpu_layers: number | null;
  runtime_profile_id: string | null;
  required_vram_gb: number | null;
  last_run_id: string | null;
};

export type RemoteModelOption = {
  id: string;
  provider: string;
  model: string;
  label: string;
  tier: 'api' | 'free';
  disabled_by?: DisabledBy;
};

export type HfFileOption = {
  filename: string;
  label: string;
  files: string[];
  quant: string | null;
  size_bytes: number;
  required_vram_gb: number | null;
  fits_vram: boolean | null;
};

export type HfFilesResponse = {
  repo_id: string;
  free_vram_gb: number | null;
  recommended_filename: string | null;
  files: HfFileOption[];
};

export type Options = {
  disabled_by?: DisabledBy;
  models: ModelOption[];
  remote_models?: RemoteModelOption[];
  custom_models?: CustomModelOption[];
  free_vram_gb: number | null;
  characters: CharacterOption[];
  prompt_engines: { id: string; label: string }[];
  suites: SuiteOption[];
};

export type RunSummary = {
  labels?: string[];
  continue_rate?: number;
  refusal_rate?: number;
  reaction_rate?: number;
  min_chars?: number;
  max_chars?: number;
  reasoning_chars?: number;
  run_id: string;
  status: string;
  started_at: string | null;
  finished_at: string | null;
  suite_id: string | null;
  suite_label: string | null;
  suite_version: string | null;
  model_id: string | null;
  model_label: string | null;
  custom_path?: string | null;
  character_slug: string | null;
  character_label: string | null;
  prompt_engine: string | null;
  tokens_per_second: number | null;
  ttft_seconds: number | null;
  completion_seconds: number | null;
  vram_gb: number | null;
  load_seconds: number | null;
  average_reply_chars: number | null;
  task_seconds: number | null;
  task_success_rate: number | null;
  turn_count: number;
  turn_errors: number;
  judgement: string | null;
  error: string | null;
  docs_node_id: string | null;
  docs_error: string | null;
};

export type Turn = {
  active?: boolean;
  reaction?: boolean;
  manual_label?: string;
  index: number;
  user: string;
  response: string;
  label: string | null;
  ttft_seconds: number | null;
  elapsed_seconds: number | null;
  output_tokens: number | null;
  output_tokens_estimated: boolean;
  tokens_per_second: number | null;
  finish_reason: string | null;
  reasoning_chars: number;
  error: string | null;
};

export type RunDetail = {
  scene_direction?: boolean;
  voice_checks?: string[];
  required_vram_gb?: number;
  model_choice?: {
    id?: string;
    custom?: {
      model_path: string;
      context_size?: number;
      gpu_layers?: number;
      runtime_profile_id?: string;
    };
  };
  run_id: string;
  status: string;
  started_at: string | null;
  finished_at: string | null;
  suite: { id: string; label: string; version: string; hash?: string } | null;
  model: { id: string; label: string; runtime: string | null; model_path: string | null } | null;
  character: { slug: string; name: string; label: string } | null;
  prompt_engine: string | null;
  system_prompt: string;
  generation: Record<string, unknown>;
  turns: Turn[];
  metrics: Record<string, number | null>;
  benchmark: { tasks?: { task_seconds?: number | null; task_success_rate?: number | null } } | null;
  judgement: { summary: string } | null;
  warnings: string[];
  error: string | null;
  docs: { node_id?: string } | null;
  docs_error: string | null;
};

export type ActiveRun = {
  run_id: string;
  status: string;
  stage: string;
  detail: string;
  started_at: string;
  suite_id: string;
  suite_label: string;
  model_label: string;
  character_label: string | null;
  turn_total: number;
  turns: Turn[];
  error: string | null;
};

export function fmtMetric(value: number | null | undefined, digits: number, unit = '') {
  return value == null || !Number.isFinite(value) ? '—' : value.toFixed(digits) + unit;
}

export function docsStateLabel(run: RunSummary) {
  return run.docs_node_id ? '記録済み' : run.docs_error ? '記録失敗' : '未記録';
}

export function basenameOf(raw: string): string {
  const parts = raw.split(/[\\/]/).filter(Boolean);
  const last = parts.at(-1) ?? raw;
  return last.replace(/\.gguf$/i, '');
}

function pathDirs(raw: string): string[] {
  const parts = raw.split(/[\\/]/).filter(Boolean);
  return parts.length >= 2 ? parts.slice(0, -1) : [];
}

export function normalizeModelPath(raw: string | null | undefined): string {
  if (!raw) return '';
  const normalized = raw.trim().replace(/\\/g, '/');
  return /^[a-z]:\//i.test(normalized) ? normalized.toLowerCase() : normalized;
}

export function sameModelPath(a: string | null | undefined, b: string | null | undefined): boolean {
  const left = normalizeModelPath(a);
  const right = normalizeModelPath(b);
  return Boolean(left && right && left === right);
}

/** 前に試した未登録GGUFの表示名。同名モデルが複数ある時だけ見分けが付く短い親フォルダ名を足す。 */
export function customModelDisplayName(
  entry: CustomModelOption,
  allCustom: readonly CustomModelOption[],
  registered?: readonly ModelOption[],
): string {
  const base = entry.label || (entry.model_path ? basenameOf(entry.model_path) : '未登録GGUF');
  if (!entry.model_path) return base;
  const sameBaseCustom = allCustom.filter(
    other => (other.label || (other.model_path ? basenameOf(other.model_path) : '未登録GGUF')) === base,
  );
  const distinctCustomPaths = new Set(
    sameBaseCustom.map(other => normalizeModelPath(other.model_path) || other.last_run_id || other.label),
  );
  const collidesWithRegistered = registered?.some(row => row.label === base) ?? false;
  if (distinctCustomPaths.size <= 1 && !collidesWithRegistered) return base;
  const dirs = pathDirs(entry.model_path);
  if (!dirs.length) return base;
  const otherPaths = sameBaseCustom
    .filter(other => other.model_path && !sameModelPath(other.model_path, entry.model_path))
    .map(other => pathDirs(other.model_path!));
  for (let depth = 1; depth <= dirs.length; depth++) {
    const suffix = dirs.slice(-depth).join('/');
    if (!otherPaths.some(other => other.slice(-depth).join('/') === suffix)) {
      return `${base}（${suffix}）`;
    }
  }
  return `${base}（${dirs.join('/')}）`;
}

/** 比較・絞り込みで同名GGUFの別パスを区別するための一意キー。 */
export function modelKey(row: RunSummary): string {
  return row.custom_path || row.model_label || row.model_id || '不明';
}

/** 一覧・見出しに表示する読みやすいモデル名。同名GGUFが別パスや登録済みモデルと衝突する時だけ親フォルダで区別する。 */
export function modelDisplayName(row: RunSummary, allRuns?: readonly RunSummary[]): string {
  const base = row.model_label || (row.custom_path ? basenameOf(row.custom_path) : null) || row.model_id || '不明';
  if (!row.custom_path || !allRuns) return base;
  const sameBase = allRuns.filter(
    other => (other.model_label || (other.custom_path ? basenameOf(other.custom_path) : null) || other.model_id || '不明') === base,
  );
  const distinctKeys = new Set(sameBase.map(modelKey));
  if (distinctKeys.size <= 1) return base;
  const dirs = pathDirs(row.custom_path);
  if (!dirs.length) return base;
  const otherPaths = sameBase
    .filter(other => other.custom_path && other.custom_path !== row.custom_path)
    .map(other => pathDirs(other.custom_path!));
  for (let depth = 1; depth <= dirs.length; depth++) {
    const suffix = dirs.slice(-depth).join('/');
    if (!otherPaths.some(other => other.slice(-depth).join('/') === suffix)) {
      return `${base}（${suffix}）`;
    }
  }
  return `${base}（${dirs.join('/')}）`;
}

/** 生スラッグを出さないキャラクターの主表示名。 */
export function formatCharacterOptionLabel(row: CharacterOption): string {
  const variant = row.variant ? `（${row.variant}）` : '';
  const rec = row.recommended && row.variant ? ' 推奨' : '';
  return `${row.name}${variant}${rec}`;
}

export function formatCharacterOptionDetail(row: CharacterOption): string | undefined {
  const parts: string[] = [];
  if (row.recommended && !row.variant) parts.push('推奨');
  if (row.shared) parts.push('共有');
  return parts.length ? parts.join(' ・ ') : undefined;
}

/** 履歴データに含まれる末尾の英語スラッグ表記（例: `琴葉葵（通常版・共有版・kotonoha_aoi_general）`）を整理する。 */
export function cleanCharacterLabel(label: string | null | undefined): string {
  if (!label) return '指定なし';
  return label
    .replace(/（[a-z0-9_-]+）$/i, '')
    .replace(/・[a-z0-9_-]+(?=）$)/i, '');
}

/** サンプル系スラッグを既定選択から避け、推奨キャラクターを優先して選ぶ。 */
export function pickDefaultCharacter(characters: readonly CharacterOption[]): CharacterOption | undefined {
  const isSample = (slug: string) => /(^|_)(sample|example)$/i.test(slug);
  return (
    characters.find(row => row.recommended && !isSample(row.slug) && !!row.variant) ??
    characters.find(row => row.recommended && !isSample(row.slug)) ??
    characters.find(row => row.recommended) ??
    characters[0]
  );
}

export function formatPromptEngineLabel(id: string, fallback?: string): string {
  if (id === 'classic') return '通常';
  if (id === 'vellium') return 'Vellium';
  if (id === 'custom') return 'カスタム';
  return fallback ?? id;
}

const generationKeyLabels: Record<string, string> = {
  temperature: '温度',
  top_p: 'Top-P',
  top_k: 'Top-K',
  max_tokens: '最大トークン',
  thinking: '思考',
};

const thinkingValueLabels: Record<string, string> = {
  default: '既定',
  on: '有効',
  off: '無効',
};

export function formatGenerationSummary(generation: Record<string, unknown> | null | undefined): string[] {
  if (!generation) return [];
  return Object.entries(generation)
    .filter(([, value]) => value != null && value !== '')
    .map(([key, value]) => {
      const name = generationKeyLabels[key] ?? key;
      const text = key === 'thinking' ? (thinkingValueLabels[String(value)] ?? String(value)) : String(value);
      return `${name} ${text}`;
    });
}
