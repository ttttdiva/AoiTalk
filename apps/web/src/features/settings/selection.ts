import type { components } from '../../openapi';

export interface CatalogModel {
  label?: string;
  score: number | null;
  input_usd_per_1m: number | null;
  output_usd_per_1m: number | null;
  pricing_url?: string | null;
  price_checked_at?: string | null;
  confidence?: string;
  score_source?: string;
  score_note?: string;
  price_source?: string;
  price_note?: string;
}

export interface Model {
  disabled_by?: import('../modelAvailability').DisabledBy;
  status_label?: string;
  id: string;
  model_id: string;
  label: string;
  executor: string;
  score?: number | null;
  observed_model_id?: string;
  cost_tier: string;
  funding_class?: string;
  credit_allowance_status?: {
    open: boolean;
    reason: string;
    reason_label: string;
    safety_offset_usd: string;
    effective_cap_usd: string | null;
    limit_usd: string | null;
  } | null;
  note?: string;
  allowance_ids?: string[];
  priority_effort_options?: string[];
  route: {provider?:string; model?:string; pool_id?:string; billing?:string; effort?:string};
}

export interface Candidate {
  ledger_id: string;
  model_id: string;
  provider?: string;
  model?: string;
  pool_id?: string;
  effort?: string;
  billing?: string;
  route_stage: string;
  score?: number | null;
  quality_target?: number;
  exclusion?: string | null;
  alternative?: boolean;
  selection_reason?: string;
  billing_cost?: string;
  allowance_ids?: string[];
  resets_at?: string | null;
  used_ratio?: number | null;
}

export interface Role {
  /** 会話・計画・秘書・司書だけが持つ。ほかの役割は、難易度で決まる。 */
  minimum?:number;
  efforts:Record<string,string>;
  banned:string[];
  reserve:string[];
}

export type JobScope = 'lead_only' | 'all_jobs';
export interface PurposeRule {mode:'legacy'|'split';desk_min_tps:number|null}
export interface PurposeGroup {
  id:string;executor:string;provider:string;ledger_ids:string[];allowance_ids:string[];
  desk_min_tps_default:number|null;desk_measured_tps:Record<string,number|null>;
}
export interface Policy {
  version:2;
  job_model_scope?:Record<string,JobScope>;
  job_harness_scope?:Record<string,JobScope>;
  purpose_allowance_policy?:Record<string,PurposeRule>;
  roles:Record<string,Role>;
  role_order:Record<string,string[][]>;
}

export interface Quota {
  used_ratio?:number|null;
  resets_at?:string|null;
  exhausted_until?:string|null;
  recovery_pending?:boolean;
  next_check_at?:string|null;
  observed_at?:string|null;
  windows?:{key:string;used_ratio:number|null;minutes:number|null;resets_at:string|null;rolls_over:boolean}[];
}

interface HarnessScopeGroup {
  id:string;
  providers:string[];
  ledger_ids:string[];
  funding_classes:string[];
  shared_allowance_ids:string[];
}

export interface Team {
  model_ledger:Model[];
  model_job_scope_editor?: true;
  model_job_harness_scope_groups?:HarnessScopeGroup[];
  purpose_allowance_groups?:PurposeGroup[];
  credit_allowance?: Record<string, components['schemas']['CreditAllowanceView']>;
  disabled_models:string[];
  model_selection:Policy;
  model_catalog:Record<string,CatalogModel>;
  providers?:{id:string;available?:boolean|null;status_label?:string;quota?:Quota}[];
  auto_routes?:Record<string,Record<string,Candidate[]>>;
}

export const names:Record<string,string> = {
  desk:'会話', design:'計画', coding:'実装', research:'調査', worker:'作業',
  review:'確認', secretary:'秘書', librarian:'司書',
};

export const effortOptions = ['low', 'medium', 'high', 'xhigh'] as const;

const poolNames: Record<string, string> = {
  coordinator: '自動振り分けプール',
  'free-team': 'Free Team プール',
};

export function poolLabel(poolId: string): string {
  return poolNames[poolId] ?? poolId;
}

const providerLabels: Record<string, string> = {
  openai: 'OpenAI API',
  anthropic: 'Claude (Anthropic)',
  gemini: 'Gemini',
  google: 'Gemini',
  openrouter: 'OpenRouter',
  'nvidia-nim': 'NVIDIA NIM',
  'codex-cli': 'Codex',
  'claude-cli': 'Claude Code',
  'claude-code': 'Claude Code',
  'antigravity-cli': 'Antigravity',
  'grok-cli': 'Grok CLI',
  grok: 'Grok',
  xai: 'Grok',
  deepseek: 'DeepSeek',
  deepinfra: 'DeepInfra',
  kimi: 'Kimi',
  moonshot: 'Kimi',
  mistral: 'Mistral',
  'mistral-vibe-cli': 'Mistral Vibe',
  groq: 'Groq',
  cohere: 'Cohere',
  ollama: 'Ollama',
  sglang: 'SGLang',
  'vercel-gateway': 'Vercel AI Gateway',
  'vercel-credits': 'Vercel',
  vercel: 'Vercel',
  openai_compatible_local: 'ローカルLLM',
  mage_vl: 'Mage-VL',
  'routing-profile': 'AoiTalk',
  'opencode-go': 'OpenCode Go',
  'opencode-free-cli': 'OpenCode Free',
  kilo: 'Kilo',
  blockrun: 'BlockRun',
  ovh: 'OVHcloud',
  zai: 'Z.ai',
  cloudflare: 'Cloudflare',
  // edition:personal begin free-team
  hiapi: 'HiAPI',
  // edition:personal end free-team
};

export function readableProvider(id: string, fallbackLabel?: string): string {
  if (fallbackLabel && fallbackLabel !== id) return fallbackLabel;
  return providerLabels[id] ?? providerLabels[id.toLowerCase()] ?? fallbackLabel ?? id;
}

const tier: Record<string,string> = {
  free_daily:'日次無料枠',free_first:'無料',subscription:'定額',
  promo_credit:'付与枠',metered:'従量課金',paid:'有料',purchased_credit:'購入済みクレジット',
  local_gpu:'ローカル',free_fallback:'無料の予備',prepaid:'有料残高',granted_credit:'月次配布クレジット',
};
export function fundingLabel(row: Pick<Model, 'funding_class' | 'cost_tier' | 'credit_allowance_status'>): string {
  const key = row.funding_class || row.cost_tier;
  const base = tier[key] || key;
  return row.credit_allowance_status ? base + (row.credit_allowance_status.open ? '（利用可能）' : '（停止中）') : base;
}

const reasons:Record<string,string> = {
  provider_authentication_required:'要ログイン',
  // edition:personal begin free-team
  free_cloud_disabled_by_owner:'経路が無効',
  free_cloud_key_not_configured:'APIキー未設定',free_cloud_account_id_not_configured:'アカウント未設定',
  free_cloud_free_plan_disabled:'無料プラン未確認',free_cloud_connection_not_verified:'接続未確認',
  // edition:personal end free-team
  purpose_requires_neon:'この用途はNeonのみ', purpose_requires_helium:'この用途はHeliumのみ',
  purpose_unclassified:'用途または難度が未確定。この枠では待機', purpose_wire_unclassified:'実行するモデルまたは枠を確認できない',
  purpose_desk_quality:'会話の必要性能を満たさない', purpose_desk_speed:'会話の最低速度を満たさない',
  purpose_desk_speed_unmeasured:'設定した最低速度を判定できる同一経路の実測がない',
  job_model_reserved:'モデルを責任者の計画に温存', job_harness_reserved:'プロバイダーを責任者の計画に温存',
  conversation_tools_unavailable:'AoiTalkの道具を使えないので、会話では自動で選ばない',
  role_banned:'役割で禁止', duplicate_effort:'同じモデル・強度の候補と重複', model_disabled:'モデルが無効', harness_paused:'経路が無効',
  quota_exhausted:'枠切れ', effort_unavailable:'強度を利用不可',
  route_unconfigured:'経路未設定', harness_unavailable:'サーバーエラー', server_error:'サーバーエラー', cooldown:'クールタイム', concurrency_limit:'同時実行の上限',
  metered_billing_disabled:'課金未許可', balance_unknown:'残高を確認できない', api_billing_policy:'課金条件外', campaign_unavailable:'付与枠を利用不可',
  image_unsupported:'画像非対応', excluded_ledger_id:'除外した経路',
  sakana_workspace_or_not_ready:'作業環境または接続が未対応', gemini_free_unavailable:'無料枠を利用不可',
};
export const selectedBy:Record<string,string> = {
  temporary:'一時優先', easy_free:'軽作業の無料枠', explicit:'明示順位',
  automatic:'性能点順',sparing:'軽いモデルが先',reserve:'予備',desk_free:'無料の予備',last:'最終予備',
};
export function status(candidate:Candidate) {
  if (candidate.exclusion) return reasons[candidate.exclusion] ??
    (candidate.exclusion.endsWith('_not_ready') ? '準備未完了' : '利用不可（' + candidate.exclusion + '）');
  if (candidate.alternative) return '同枠の代替';
  if (candidate.selection_reason && selectedBy[candidate.selection_reason]) return selectedBy[candidate.selection_reason]!;
  return candidate.route_stage === 'reserve' ? '予備' : '通常';
}

export const scopeId = (id:string) => id.startsWith('gemini-4-neon-') ? 'gemini-4-neon' : id;
export const jobScope = (policy:Policy,id:string):JobScope => policy.job_model_scope?.[scopeId(id)] ?? 'all_jobs';

const isLeadRole = (role:string) => role==='design';
const restrictedByRole = (policy:Policy,role:string,id:string) => !isLeadRole(role) && jobScope(policy,id)==='lead_only';

export const restrictedByRoute = (policy:Policy,role:string,route:Model,groups:HarnessScopeGroup[]=[]) =>
  (!isLeadRole(role) && groups.some(group=>group.ledger_ids.includes(route.id) && policy.job_harness_scope?.[group.id]==='lead_only')) ||
  restrictedByRole(policy,role,route.model_id);
