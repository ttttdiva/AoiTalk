export const roundWeeklyHours = (value: number) => Math.round(value * 10) / 10;
import { effortLabel } from "@/lib/effort-labels";
import { isFreeCloudProvider } from "@/lib/free-cloud-providers";
import type { getLlmModelCatalog } from "@/lib/chat-api";
import type { ModelRoute } from "@/lib/model-roles-api";
import { ROUTE_BILLING_LABELS, hasRouteBilling, openAiFreeRouteReason, paidPermitted, routeBillingBlocked, routeBillingOf, savedRouteBillingClass } from "@/lib/model-role-billing";

export type Role = "plan" | "work_workspace" | "work" | "review" | "return";
export type Tier = "light" | "standard" | "hard";
/** A route of the server's preview: where it came from in the ledger, and whether it is the reserve stage (予備の段). */
export type PreviewRoute = ModelRoute & { ledger_id?: string; route_stage?: "main" | "reserve"; use?: Use; score?: number | null; model?: string; effort?: string | null };
export type Routes = Partial<Record<Role, Partial<Record<Tier, PreviewRoute[]>>>>;
export type Use = "desk" | "supervisor" | "design" | "team_lead" | "review" | "lead" | "coding" | "vision" | "ui_design" | "writing" | "worker" | "light" | "nsfw" | "aux" | "secretary" | "librarian";
export type CostTier = "free_daily" | "free_first" | "unlimited" | "subscription" | "local_gpu" | "free_fallback" | "prepaid";
export type ResetPeriod = "daily" | "weekly" | "none";
export type LedgerValues = { cost_tier: CostTier; concurrency: number; enabled: boolean };
export type LedgerEntry = LedgerValues & { status_label?: string; id: string; label: string; executor: string; route: ModelRoute; defaults: Omit<LedgerValues, "enabled">; model_id?: string; score?: number | null; priority_effort_options?: string[]; note?: string; reset_period?: ResetPeriod };
export type RouteUses = Partial<Record<Role, Partial<Record<Tier, Use[]>>>>;
export type Quota = { recovery_pending?: boolean; effective_weekly_hours?: number | null; reserved?: boolean; probe?: boolean; used_ratio?: number | null; resets_at?: string | null; source?: "measured" | "estimated" | "unknown"; exhausted_until?: string | null; hours_since_reset?: number; detail?: string };
export type QuotaWindow = { reset_weekday: number; reset_time: string; timezone: string; weekly_budget_hours: number | null };
export type Provider = { quota?: Quota | null; id: string; label: string; available?: boolean | null; status?: string; status_label?: string; detail?: string; success_7d?: number; failure_7d?: number; last_failure?: string | { class?: string; at?: string | null } | null; api?: boolean; sign_in_status?: string };
export type TaskDispatch = { enabled: boolean; max_concurrent: number; max_auto_retries: number };
export type ApprovalPolicy = "assisted_only" | "always" | "never";
export type LocalRoute = { provider: string; model: string } | null;
/**
 * 成人向けチーム. `members` is read-only: the specialty team's executors, in the server's order.
 * `paid_fallback` adds DeepInfra (従量課金, this team only) after them.
 */
export type SpecialtyTeam = { label: string; members: string[]; local_route: LocalRoute; paid_fallback: boolean; usable: string[]; agents: { id: string; name: string; slug: string }[]; /** The local model's state, worded by the server. */ local_detail?: string };
export type PriorityUse = import("@/lib/api-types.gen").components["schemas"]["ModelPriorityCreateItem"]["use"];
export type ModelPriorityRule = {
  id: string;
  ledger_id: string;
  ledger_label: string;
  executor: string;
  use: PriorityUse;
  use_label: string;
  direction: "prefer" | "avoid";
  rank?: number | null;
  effort?: string | null;
  expires_at?: string | null;
  until_reset: boolean;
  reason?: string;
  created_at: string;
};
export type PriorityCreateItem = { ledger_id: string; use: PriorityUse; direction: "prefer" | "avoid"; expires_at?: string | null; until_reset?: boolean; rank?: number | null; effort?: string | null; reason?: string; replace_rule_id?: string; order_only?: boolean };
export type LifecycleStatus = "adopted" | "testing" | "reserve" | "rejected" | "deleted" | "unknown";
export type LifecycleMeasurement = { kind: "measured" | "reported"; measured_on: string | null; metrics: string; conditions: string; source: string };
/** Owner-recorded lifecycle note of one model (never changes routing). */
export type LifecycleRecord = { label: string; tags: string[]; usage: string; status: LifecycleStatus; reason: string; introduced_on: string | null; last_evaluated_on: string | null; measurements: LifecycleMeasurement[] };
export type LifecycleHistoryItem = LifecycleRecord & { updated_at: string; replaced_at: string };
export type LifecycleRow = {
  id: string; label: string; source: "ledger" | "decision" | "retired" | "record"; executor: string; model: string;
  record: (LifecycleRecord & { updated_at: string }) | null; effective_status: LifecycleStatus; default_reason: string;
  /** Facts the server configuration proves (selected default, Job route, …), not an owner judgement. */
  active_uses: string[]; history: LifecycleHistoryItem[]; history_count: number;
};
export type ModelLifecycleView = { statuses: { id: LifecycleStatus; label: string }[]; measurement_kinds: { id: LifecycleMeasurement["kind"]; label: string }[]; rows: LifecycleRow[] };
export type Team = { model_lifecycle?: ModelLifecycleView; specialty_teams?: Record<string, SpecialtyTeam>; local_route?: LocalRoute; approval_policy?: ApprovalPolicy; disabled_models?: string[]; provider_billing: Record<string, "free" | "paid">; workspace_work?: Record<string, WorkspaceWork>; model_ledger?: LedgerEntry[]; model_priorities?: ModelPriorityRule[]; auto_routes?: Routes; auto_route_uses?: RouteUses; providers: Provider[]; quota_windows?: Record<string, QuotaWindow>; response_timeouts?: Record<string, number>; task_dispatch?: TaskDispatch; detection_refreshing?: boolean };
/** PC 作業（ファイルを触る工程に入れるか）: the saved value and the server default, per executor that can work on the PC. */
export type WorkspaceWork = { enabled: boolean; default: boolean };
export type Catalog = Awaited<ReturnType<typeof getLlmModelCatalog>> & { local_inventory_pending?: boolean };

export const ROLE_IDS: Role[] = ["plan", "work_workspace", "work", "review", "return"];
export const TIER_IDS: Tier[] = ["light", "standard", "hard"];
export const roles: Record<Role, string> = { plan: "計画", work_workspace: "作業：コード", work: "作業：文章・調査", review: "レビュー", return: "結果の返却" };
export const roleTitles: Record<Role, string> = { plan: "リーダー：計画・設計", work_workspace: "作業：コード（開発・運用でファイルを触る）", work: "作業：文章・調査", review: "レビュー", return: "結果の返却" };
export const tiers: Record<Tier, string> = { light: "軽い", standard: "標準", hard: "難しい" };
/** The stages whose steps touch files on the PC; an executor set to 作業不可 is skipped there on every route. */
export const WORKSPACE_ROLES: Role[] = ["work_workspace"];
/** Names of the executors the specialty team can pick, and of the paid last member. */
export const SPECIALTY_LABELS: Record<string, string> = { grok: "Grok Build", grok_bot: "Grok Bot", local_llm: "ローカル LLM / Strata", muse: "Muse", hiapi: "HiAPI · DeepSeek V4.1 Flash", gpt_dots: "GPT dots", deepinfra: "DeepInfra · DeepSeek V4 Flash" };
/**
 * The members in the order the server tries them: the executors the ledger picks (read-only, from the server), then
 * DeepInfra when `paid_fallback` is on.
 */
export function specialtyMembers(specialty: SpecialtyTeam): [string, string][] {
  const ids = [...specialty.members.filter(id => id !== "deepinfra"), ...(specialty.paid_fallback ? ["deepinfra"] : [])];
  return ids.map(id => [id, SPECIALTY_LABELS[id] ?? id]);
}
export const useLabels: Record<Use, string> = { desk: "窓口", supervisor: "統括", design: "設計", team_lead: "チームリーダー", review: "レビュー", lead: "設計・統括", coding: "言語・コーディング", vision: "視覚（画像・3D）", ui_design: "UI・UXデザイン", writing: "日本語文章作成", worker: "作業担当", light: "簡単な判断", nsfw: "NSFW（成人向け）", aux: "補助", secretary: "秘書（Task整理）", librarian: "司書（Docs・記憶）" };
export const costTierLabels: Record<CostTier, string> = { free_daily: "毎日の無料枠", free_first: "無料を先に使う", unlimited: "実質無制限", subscription: "定額（週次枠）", local_gpu: "ローカル（GPU）", free_fallback: "無料の予備", prepaid: "有料残高（無料枠の後）" };
export const resetPeriodLabels: Record<ResetPeriod, string> = { daily: "毎日リセット", weekly: "週次リセット", none: "リセットなし" };
/** The order the server picks within a cell, said in one line (lane panel, help). */
export const PICK_ORDER_TEXT = "役割ごとの必要性能と優先順位、利用枠の状態、共通性能点と標準単価をもとに選択します。";
export function formatPriorityDeadline(rule: Pick<ModelPriorityRule, "expires_at" | "until_reset">): string {
  const formatted = rule.expires_at ? formatMinute(rule.expires_at, { weekday: true }) : "";
  if (rule.until_reset) return formatted ? `週次リセットまで（${formatted}）` : "週次リセットまで";
  return formatted ? `${formatted} まで` : "期限未設定";
}
/** Catalog provider id → executor id. */
export const aliases: Record<string, string> = { "claude-cli": "claude_code", "claude-duet": "claude_duet", "codex-cli": "codex", "antigravity-cli": "antigravity", "grok-cli": "grok", "grok-bot": "grok_bot", "gemini-web": "gemini_web", "sakana-web": "sakana_web", "gpt-dots": "gpt_dots", "muse-remote": "muse", "routing-profile": "pool", ollama: "local_llm", sglang: "local_llm", openai_compatible_local: "local_llm" };
export const LOCAL_PROVIDERS = ["ollama", "sglang", "openai_compatible_local"];
export const providerId = (route: ModelRoute): string => route.kind === "pool" ? "pool" : aliases[route.provider] ?? route.provider;
export const modelNames: Record<string, string> = { "claude-opus-5-6": "Opus 5.6", "claude-sonnet-5-6": "Sonnet 5.6", "gemini-4-hydrogen-high": "Gemini 4 Hydrogen", "gemini-4-neon-low": "Gemini 4 Neon", "gemini-4-neon-medium": "Gemini 4 Neon", "gemini-4-neon-high": "Gemini 4 Neon", "gemini-4-neon-xhigh": "Gemini 4 Neon", "gpt-6.1-terra": "GPT-6.1 Terra", "gpt-6.1-sol": "GPT-6.1 Sol", "gpt-5.6-sol": "GPT-5.6 Sol", "gpt-5.6-luna": "GPT-5.6 Luna", "grok-4.7": "Grok 4.7", "grok-4.7-build-fast": "Grok 4.7 Build Fast（2倍消費）", "grok-bot": "Grok Bot", "muse-chat": "Muse", "gpt-dots": "GPT dots", cue: "Cue", pickle: "Pickle" };
export const poolNames: Record<string, string> = { heavy: "重い仕事用", light: "軽い仕事用", coordinator: "取りまとめ用", coding: "コード用" };
export const executorGroups = [["sub", "サブスク CLI"], ["app", "アプリ・リモート"], ["api", "API"], ["pool", "無料枠"], ["local", "ローカル"]] as const;
export type ExecutorGroup = typeof executorGroups[number][0];
export const executorGroup = (p: Pick<Provider, "id" | "api">): ExecutorGroup => p.id === "pool" ? "pool" : p.id === "local_llm" ? "local" : p.api ? "api" : ["muse", "grok_bot", "gpt_dots", "cue", "pickle", "gemini_web", "sakana_web", "claude_duet"].includes(p.id) ? "app" : "sub";
const kinds: Record<string, string> = { claude_duet: "Web サービス", grok_bot: "デスクトップアプリ", gemini_web: "Web サービス", sakana_web: "Web サービス", muse: "Web サービス", gpt_dots: "Slack 経由", pool: "Free Team", local_llm: "ローカル" };
export const executorKind = (p: Pick<Provider, "id" | "api">): string => kinds[p.id] ?? (p.api ? "API" : "サブスク CLI");
/** The server words its warnings with executor ids (「grok_bot は…」); show the executor's display name instead. */
export function withExecutorNames(text: string, providers: Pick<Provider, "id" | "label">[]): string {
  return providers.reduce((result, p) => result.replace(new RegExp(`(^|[^A-Za-z0-9_])${p.id}(?![A-Za-z0-9_])`, "g"), (_, before: string) => `${before}${executorLabel(p)}`), text);
}
export const executorLabel = (p: Pick<Provider, "id" | "label">): string => p.id === "pool" ? "Gemini API（無料枠）" : p.id === "gemini" ? "Gemini API（従量課金）" : p.label;

const modelLabel = (route: ModelRoute, catalog: Catalog | null): string => {
  if (route.kind === "pool") return poolNames[route.pool_id] ?? route.pool_id;
  const catalogLabel = catalog?.providers.find(p => p.id === route.provider)?.models.find(m => m.id === route.model)?.label;
  return catalogLabel && catalogLabel.toLowerCase() !== route.model.toLowerCase() ? catalogLabel : modelNames[route.model] || catalogLabel || route.model;
};
/**
 * Model and thinking depth, e.g. 「Opus 5.6（高）」. A paid OpenAI / OpenRouter route says so (「GPT-5.6 Sol（高） · 従量課金」);
 * the free route is the default and stays unmarked on cards, so the paid ones stand out.
 */
export const routeModelText = (route: PreviewRoute, catalog: Catalog | null): string => {
  if (route.kind === "pool" && route.model === "gemini-4-neon" && route.effort === "high") {
    return "Gemini 4 Neon High · プロモーションクレジット";
  }
  return `${modelLabel(route, catalog)}${route.kind === "llm" && route.effort ? `（${effortLabel(route.effort)}）` : ""}${route.kind === "llm" && route.provider === "hiapi" ? (savedRouteBillingClass(route, { freeRoutes: new Map() }) === "free" ? " · 無料枠" : " · 従量課金") : routeBillingOf(route) === "paid" ? ` · ${ROUTE_BILLING_LABELS.paid}` : ""}`;
};
/** Executor and model, e.g. 「Claude Code Opus 5.6（高）」. */
export const description = (route: ModelRoute, providers: Provider[], catalog: Catalog | null): string => {
  if (route.kind === "pool") return `無料枠プール ${routeModelText(route, catalog)}`;
  const provider = providers.find(p => p.id === providerId(route));
  const label = provider ? executorLabel(provider) : catalog?.providers.find(p => p.id === route.provider)?.label ?? route.provider;
  return `${label} ${routeModelText(route, catalog)}`;
};

/** Billing class shown for the Chat model (「無料枠」「サブスク」「従量課金」…). OpenAI / OpenRouter follow the route's own mark. */
export function billingKind(provider: string, model: string, billing?: "paid" | null): string {
  void model;
  if (["claude-cli", "codex-cli", "antigravity-cli", "grok-cli"].includes(provider)) return "サブスク";
  if (provider === "routing-profile") return "Free Team";
  if (LOCAL_PROVIDERS.includes(provider)) return "ローカル";
  if (["grok-bot", "muse-remote", "gpt-dots", "cue", "pickle", "gemini-web", "sakana-web"].includes(provider)) return "アプリ";
  if (hasRouteBilling(provider)) return ROUTE_BILLING_LABELS[billing === "paid" ? "paid" : "free"];
  return "従量課金";
}

const failureNames: Record<string, string> = { quota_exhausted: "利用上限", rate_limited: "クールタイム", unavailable: "サーバーエラー", authentication: "サインイン切れ", timeout_pre_effect: "サーバーエラー", timeout: "サーバーエラー", invalid_output: "出力の形式違い", tool_denied: "ツールの拒否", interrupted: "中断", cancelled: "取り消し", budget_exceeded: "予算超過", permanent: "恒久的な失敗" };
export function formatMinute(value: string | null | undefined, options: { weekday?: boolean; timezone?: string } = {}): string {
  if (!value) return "";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  try {
    const parts = new Intl.DateTimeFormat("ja-JP", { timeZone: options.timezone ?? "Asia/Tokyo", month: "numeric", day: "numeric", weekday: options.weekday ? "short" : undefined, hour: "2-digit", minute: "2-digit", hour12: false }).formatToParts(date);
    const get = (type: string) => parts.find(p => p.type === type)?.value ?? "";
    return `${get("month")}/${get("day")}${options.weekday ? `(${get("weekday")})` : ""} ${get("hour")}:${get("minute")}`;
  } catch { return value; }
}
/** 「利用上限（11/18 21:01）」. */
export function lastFailureText(p: Provider): string {
  const failure = p.last_failure;
  if (!failure) return "";
  const cls = typeof failure === "string" ? failure : failure.class ?? "";
  const at = typeof failure === "string" ? null : failure.at;
  const name = failureNames[cls] ?? (cls || "実行失敗");
  return at ? `${name}（${formatMinute(at)}）` : name;
}

export type ExecutorStateKey = "checking" | "off" | "notcfg" | "signin" | "down" | "exhausted" | "unknown" | "ready";
export type ExecutorState = { key: ExecutorStateKey; tone: "neutral" | "attn" | "fail" | "ready"; word: string; why?: string; fix?: string };
export function getExecutorState(p: Provider, checking = false, now = Date.now()): ExecutorState {
  if (checking) return { key: "checking", tone: "neutral", word: "確認中" };
  if (p.status === "not_configured") return { key: "notcfg", tone: "neutral", word: p.status_label || "未設定", why: `接続先が見つかりません（${p.detail ?? ""}）。`, fix: "「言語モデル › 接続・ローカル」で接続先とモデルを用意してから「再確認」を押します。" };
  const failure = typeof p.last_failure === "string" ? p.last_failure : p.last_failure?.class;
  if (p.id === "muse" && (p.sign_in_status === "sign_in_required" || p.status === "sign_in_required" || failure === "authentication")) return { key: "signin", tone: "attn", word: "要サインイン", why: "サインインが切れています。", fix: "「サインイン」を押し、開いた窓でサインインします。" };
  if (p.available === false) return { key: "down", tone: "fail", word: p.status_label || "サーバーエラー", why: p.detail, fix: "相手のアプリやサーバーを起動してから「再確認」を押します。" };
  if (p.quota?.exhausted_until && Date.parse(p.quota.exhausted_until) > now) return { key: "exhausted", tone: "attn", word: p.quota.probe ? "枠切れ・復帰待ち" : "枠切れ", why: p.quota.probe ? `残高切れ${p.quota.detail?.match(/（(\d{1,2}:\d{2}) に確認）/) ? `（${p.quota.detail.match(/（(\d{1,2}:\d{2}) に確認）/)![1]} に確認）` : ""}。約30分ごとに復帰を確かめ、戻りしだい自動で使います。` : `${formatMinute(p.quota.exhausted_until)} まで使いません。`, fix: "何もしなくて構いません。" };
  if (p.quota?.recovery_pending || p.status_label === "クールタイム") return { key: "down", tone: "attn", word: "クールタイム" };
  if (p.status_label === "サーバーエラー") return { key: "down", tone: "fail", word: p.status_label };
  if (p.available == null) return { key: "unknown", tone: "neutral", word: "未確認", why: "まだ状態を確かめていません。", fix: "「再確認」を押します。" };
  return { key: "ready", tone: "ready", word: "使える", why: p.detail || "使える状態です。" };
}
export type ExecutorBadge = { key: "idle" | "billing" | "chat" | "reserved" | "failure"; tone: "idle" | "info" | "fail"; word: string; why: string };
export type BadgeContext = { routes: Routes; specialtyMembers?: string[]; chatProvider?: string | null; billing?: Record<string, "free" | "paid">; now?: number };
export function apiBlocked(p: Pick<Provider, "id" | "api">, billing: Record<string, "free" | "paid"> = {}): boolean { return !!p.api && !["openai", "openrouter", "hiapi", "opencode-go", "mistral"].includes(p.id) && !isFreeCloudProvider(p.id) && (billing[p.id] ?? "free") !== "paid"; }
/** A route skipped at run time for billing: an API without a free route while 「無料枠だけ」, a paid OpenAI / OpenRouter route without the permission, or a free OpenRouter route on a paid model. */
export function routeBlocked(route: ModelRoute, p: Pick<Provider, "id" | "api"> | undefined, billing: Record<string, "free" | "paid"> = {}): boolean {
  if (route.kind === "llm" && route.provider === "hiapi") return savedRouteBillingClass(route, { freeRoutes: new Map() }) !== "free" && !paidPermitted("hiapi", billing);
  return (p ? apiBlocked(p, billing) : false) || (route.kind === "llm" && routeBillingBlocked(route, billing));
}
/** Why {@link routeBlocked} skips the route, for the route panel. */
export function routeBlockedReason(route: ModelRoute, providerLabel: string): string {
  if (route.kind === "llm" && route.provider === "hiapi") return "この経路は無料枠の条件を満たさず、従量課金の許可がないため実行時に飛ばされます。";
  if (route.kind === "llm" && route.billing === "paid") return `従量課金の経路ですが、${providerLabel} の課金が「無料枠だけ」なので実行時に飛ばされます。`;
  if (route.kind === "llm" && route.provider === "openrouter") return "OpenRouter の無料枠の経路で動くのは無料のモデル（:free）だけです。このモデルは実行時に飛ばされます。";
  if (route.kind === "llm" && route.provider === "openai") return `${openAiFreeRouteReason(route.model) ?? "このモデルは OpenAI の無料枠の対象ではありません"}。この無料枠の経路は実行時に飛ばされます。`;
  return "この API には無料の経路が無いため、課金が「無料枠だけ」の間は実行時に飛ばされます。";
}
const paidRoutesOf = (routes: Routes, id: string): number => Object.values(routes).reduce((n, t) => n + Object.values(t ?? {}).reduce((m, rs) => m + (rs ?? []).filter(r => r.kind === "llm" && r.billing === "paid" && r.provider === id).length, 0), 0);
export const routesUse = (routes: Routes, id: string): boolean => Object.values(routes).some(t => Object.values(t ?? {}).some(rs => rs?.some(r => providerId(r) === id)));
export function getExecutorBadges(p: Provider, context: BadgeContext): ExecutorBadge[] {
  const result: ExecutorBadge[] = [];
  const used = routesUse(context.routes, p.id);
  const chat = !!context.chatProvider && (aliases[context.chatProvider] ?? context.chatProvider) === p.id;
  const special = context.specialtyMembers?.includes(p.id) ?? false;
  const state = getExecutorState(p, false, context.now);
  if (state.key === "ready") {
    const paidStopped = hasRouteBilling(p.id) && !paidPermitted(p.id, context.billing) ? paidRoutesOf(context.routes, p.id) : 0;
    if (special && p.id === "deepinfra" && apiBlocked(p, context.billing)) result.push({ key: "billing", tone: "info", word: "成人向けだけ従量課金", why: "課金は「無料枠だけ」ですが、成人向けチームに入れているので、成人向けの仕事の最後の候補としてだけ従量課金で使います。" });
    else if (apiBlocked(p, context.billing)) result.push({ key: "billing", tone: "idle", word: "課金設定で止まる", why: "課金が「無料枠だけ」で、この API には無料の経路がありません。工程に入れても実行時に飛ばされます。" });
    else if (paidStopped) result.push({ key: "billing", tone: "idle", word: "課金設定で止まる", why: `従量課金の経路が ${paidStopped} 件ありますが、課金が「無料枠だけ」なので実行時に飛ばされます。` });
    else if (!used && !special && !chat) result.push({ key: "idle", tone: "idle", word: "出番なし", why: "どの工程・難易度にも入っていません。" });
    if (chat && !used && !special) result.push({ key: "chat", tone: "info", word: "Chat だけ", why: "全体の既定のモデルだけで使っています。" });
  }
  if (p.quota?.reserved) result.push({ key: "reserved", tone: "info", word: "成人向けに取り置き", why: "成人向けの仕事に向く担当なので、一般の仕事では後ろに回しています。止めてはいません。" });
  if ((p.failure_7d ?? 0) >= 5 && p.success_7d === 0) { const last = lastFailureText(p); result.push({ key: "failure", tone: "fail", word: `7日 失敗 ${p.failure_7d}`, why: `直近 7 日の ${p.failure_7d} 回がすべて失敗${last ? `（最後: ${last}）` : ""}。` }); }
  return result;
}
/** 持ち主の手当てが要る物だけ。「枠切れ」は枠が戻れば自動で使われるので数えない（担当の行には「枠切れ」と出る）。 */
export const needsAttention = (state: ExecutorState, badges: ExecutorBadge[]): boolean => state.key !== "off" && state.key !== "exhausted" && (["notcfg", "signin", "down", "unknown"].includes(state.key) || badges.some(b => b.tone === "fail"));
export const isIdle = (badges: ExecutorBadge[]): boolean => badges.some(b => b.tone === "idle");
/** A cell warns when nothing in it can run (empty, or every member down / unconfigured / blocked by billing). */
export function cellWarning(routes: ModelRoute[] | undefined, role: Role, providers: Provider[], billing: Record<string, "free" | "paid">, work: Record<string, boolean> = {}): boolean {
  if (!routes?.length) return true;
  return !routes.some(route => {
    const id = providerId(route); const p = providers.find(item => item.id === id);
    if (!p || (WORKSPACE_ROLES.includes(role) && work[id] === false)) return false;
    const state = getExecutorState(p);
    return state.tone !== "fail" && state.key !== "notcfg" && !routeBlocked(route, p, billing);
  });
}
