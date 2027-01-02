import { providerLabel } from "./provider-labels";
import { isFreeCloudProvider } from "./free-cloud-providers";
import { OPENAI_FREE_INELIGIBLE_REASON, OPENAI_FREE_UNKNOWN_REASON, openAiFreeModels } from "./openai-free-models";

/**
 * How a model route is paid for, from Free Team credentials (billing_mode is
 * per credential, not per provider). Anything that cannot be classified is
 * treated as paid, so it never hides a charge.
 */
export type BillingClass = "free" | "subscription" | "paid" | "local";

export const BILLING_LABELS: Record<BillingClass, string> = {
  free: "無料枠",
  subscription: "サブスク",
  paid: "従量課金",
  local: "ローカル",
};

const LOCAL_PROVIDERS = new Set(["ollama", "sglang", "openai_compatible_local", "llama_cpp", "llama-cpp", "lmstudio", "mage_vl"]);
const FREE_BILLING_MODES = new Set(["complimentary", "free_tier", "promo_credit"]);

export type FreeTeamCredential = { id: string; provider?: string; billing_mode?: string; display_name?: string };
export type FreeTeamCandidate = { id: string; provider: string; model: string; credential_profile_id?: string; enabled?: boolean; quota_pool_ids?: string[] };
export type FreeTeamQuotaPool = { id: string; credential_profile_id?: string; available?: number | null; daily_cap?: number | null; configured_daily_cap?: number | null; metric_type?: string; stop_reason?: string | null };

/**
 * OpenAI and OpenRouter routes come in two kinds: the free route (no `billing` key; the free quota only,
 * OpenRouter only for its free models) and the paid route (`billing: "paid"`; 従量課金, allowed only while
 * the provider's 課金 in エージェント編成 is 「従量課金も可」). Other API providers keep a single kind.
 */
export type RouteBilling = "free" | "paid";
export const ROUTE_BILLING_PROVIDERS = ["openai", "openrouter"] as const;
export const ROUTE_BILLING_LABELS: Record<RouteBilling, string> = { free: "無料枠", paid: "従量課金" };
export type ProviderBilling = Record<string, "free" | "paid">;
type BillingRoute = { kind?: string; provider?: string | null; model?: string | null; billing?: string | null; campaign?: string | null };

export const hasRouteBilling = (provider: string | null | undefined): boolean =>
  (ROUTE_BILLING_PROVIDERS as readonly string[]).includes((provider ?? "").trim().toLowerCase());
export const isOpenRouterFreeModel = (model: string): boolean => model === "openrouter/free" || model.endsWith(":free");

/**
 * An OpenAI model the free quota covers (exact id in the pricing catalog's `free_incentive_groups`). False while
 * the list is unknown, so nothing is offered as 無料枠 before it is confirmed.
 */
export const isOpenAiFreeModel = (model: string): boolean => openAiFreeModels()?.has(model.trim()) ?? false;

/** Why an OpenAI 無料枠 route cannot run: null when the model is covered. */
export function openAiFreeRouteReason(model: string): string | null {
  const models = openAiFreeModels();
  if (!models) return OPENAI_FREE_UNKNOWN_REASON;
  return models.has(model.trim()) ? null : OPENAI_FREE_INELIGIBLE_REASON;
}

/**
 * The kinds a model can be chosen as, free first. OpenAI models the free quota covers are free and paid, its
 * others paid only (all of them paid only until the list is known); OpenRouter's free models are free only, its
 * others paid only.
 */
export function routeBillingVariants(provider: string, model: string): RouteBilling[] {
  const id = provider.trim().toLowerCase();
  if (id === "openai") return isOpenAiFreeModel(model) ? ["free", "paid"] : ["paid"];
  if (id === "openrouter") return isOpenRouterFreeModel(model) ? ["free"] : ["paid"];
  return [];
}

/** 無料枠 / 従量課金 for an OpenAI / OpenRouter route; null for every other route. */
export function routeBillingOf(route: BillingRoute | null | undefined): RouteBilling | null {
  if (!route || (route.kind && route.kind !== "llm") || !hasRouteBilling(route.provider)) return null;
  return route.billing === "paid" ? "paid" : "free";
}

/** 「（無料枠）」「（従量課金）」 after an OpenAI / OpenRouter model; empty for other routes. */
export function routeBillingSuffix(route: BillingRoute | null | undefined): string {
  const billing = routeBillingOf(route);
  return billing ? `（${ROUTE_BILLING_LABELS[billing]}）` : "";
}

/** The provider allows paid routes (its 課金 is 「従量課金も可」). */
export const paidPermitted = (provider: string, permissions: ProviderBilling | null | undefined): boolean =>
  permissions?.[provider.trim().toLowerCase()] === "paid";

/**
 * A free route on a model the free quota does not cover never runs (OpenRouter: not a free model; OpenAI: not in
 * the catalog's free list, or the list is not known yet); a paid route runs only while permitted.
 */
export function routeBillingBlocked(route: BillingRoute, permissions: ProviderBilling | null | undefined): boolean {
  const billing = routeBillingOf(route);
  if (!billing) return false;
  if (billing === "paid") return !paidPermitted(route.provider ?? "", permissions);
  const provider = (route.provider ?? "").trim().toLowerCase();
  if (provider === "openai") return !isOpenAiFreeModel(route.model ?? "");
  return provider === "openrouter" && !isOpenRouterFreeModel(route.model ?? "");
}

/** Sets or clears the paid mark; only OpenAI / OpenRouter routes carry it. */
export function withRouteBilling<T extends { provider: string; billing?: "paid" }>(route: T, billing: RouteBilling | null | undefined): T {
  const { billing: _old, ...rest } = route;
  void _old;
  return (billing === "paid" && hasRouteBilling(route.provider) ? { ...rest, billing: "paid" } : rest) as T;
}

/** Option value for a model in a model-only select: the paid route is `<model>#paid` (as in /model-roles billing_classes). */
export const billingModelValue = (model: string, billing?: RouteBilling | "paid" | null): string => billing === "paid" ? `${model}#paid` : model;
export function parseBillingModelValue(value: string): { model: string; billing?: "paid" } {
  return value.endsWith("#paid") ? { model: value.slice(0, -5), billing: "paid" } : { model: value };
}

/**
 * Expands models into the choices shown in a picker: OpenAI / OpenRouter models become their free and paid
 * routes (labelled 「（無料枠）」「（従量課金）」), others stay as they are. Paid choices are listed after every
 * free one and only while the provider permits them, so the default pick is always free.
 */
export function expandBillingChoices<T>(items: T[], providerOf: (item: T) => string, modelOf: (item: T) => string, permissions: ProviderBilling | null | undefined): { item: T; billing: RouteBilling | null }[] {
  const free: { item: T; billing: RouteBilling | null }[] = [];
  const paid: { item: T; billing: RouteBilling | null }[] = [];
  for (const item of items) {
    const provider = providerOf(item);
    const variants = routeBillingVariants(provider, modelOf(item));
    if (!variants.length) { free.push({ item, billing: null }); continue; }
    if (variants.includes("free")) free.push({ item, billing: "free" });
    if (variants.includes("paid") && paidPermitted(provider, permissions)) paid.push({ item, billing: "paid" });
  }
  return [...free, ...paid];
}

/** Providers whose paid choices were left out because 課金 is 「無料枠だけ」 (to show where to allow them). */
export function hiddenPaidProviders(providers: { id: string; models: string[] }[], permissions: ProviderBilling | null | undefined): string[] {
  return providers.filter(p => hasRouteBilling(p.id) && !paidPermitted(p.id, permissions) && p.models.some(m => routeBillingVariants(p.id, m).includes("paid"))).map(p => p.id.toLowerCase());
}

export type BillingContext = {
  /** `provider/model` → free quota pools that pay for it. */
  freeRoutes: Map<string, FreeTeamQuotaPool[]>;
};

export function routeKey(provider: string, model: string): string {
  return `${provider}/${model}`.toLowerCase();
}

export function buildBillingContext(credentials: FreeTeamCredential[], candidates: FreeTeamCandidate[], pools: FreeTeamQuotaPool[]): BillingContext {
  const billingByCredential = new Map(credentials.map(credential => [credential.id, credential.billing_mode ?? ""]));
  const poolsByCredential = new Map<string, FreeTeamQuotaPool[]>();
  for (const pool of pools) {
    if (!pool.credential_profile_id) continue;
    poolsByCredential.set(pool.credential_profile_id, [...(poolsByCredential.get(pool.credential_profile_id) ?? []), pool]);
  }
  const freeRoutes = new Map<string, FreeTeamQuotaPool[]>();
  for (const candidate of candidates) {
    if (candidate.enabled === false || !candidate.credential_profile_id) continue;
    const mode = billingByCredential.get(candidate.credential_profile_id);
    const candidatePools = pools.filter(pool => candidate.quota_pool_ids?.includes(pool.id));
    const credentialPools = poolsByCredential.get(candidate.credential_profile_id) ?? [];
    // Complimentary OpenAI daily tokens have a quota pool but no separate credential row.
    const free = mode ? FREE_BILLING_MODES.has(mode) : credentialPools.length > 0;
    if (free) freeRoutes.set(routeKey(candidate.provider, candidate.model), candidatePools.length ? candidatePools : credentialPools);
  }
  return { freeRoutes };
}

export function routeBillingClass(provider: string, model: string, context: BillingContext): BillingClass {
  const id = provider.toLowerCase();
  if (id === "opencode-free-cli") return model.startsWith("opencode/") ? "free" : "paid";
  if (["opencode-go", "mistral", "mistral-vibe-cli"].includes(id)) return "subscription";
  // Free-only gateways: allow-listed free models, never a paid class.
  if (isFreeCloudProvider(id)) return "free";
  if (id === "hiapi") return "paid";
  if (id === "routing-profile" || id === "routing_profile") return "free";
  if (LOCAL_PROVIDERS.has(id)) return "local";
  if (context.freeRoutes.has(routeKey(provider, model))) return "free";
  // OpenRouter prices `:free` variants and its free router at zero.
  if (id === "openrouter" && (model.endsWith(":free") || model === "openrouter/free")) return "free";
  if (id.endsWith("-cli")) return "subscription";
  return "paid";
}

/** Billing class of a saved route: OpenAI / OpenRouter follow the route's own mark (as the server's billing_classes do). */
export function savedRouteBillingClass(route: BillingRoute & { pool_id?: string }, context: BillingContext): BillingClass {
  if (route.kind === "pool") return "free";
  if (route.provider?.toLowerCase() === "hiapi") return route.billing === "free" && route.campaign === "hiapi-bf2026" && route.model === "deepseek-v4.1-flash" ? "free" : "paid";
  return routeBillingOf(route) ?? routeBillingClass(route.provider ?? "", route.model ?? "", context);
}

/** `GET /model-roles` `billing_classes`: the server's class per saved role route (key: `pool/<id>` or `<provider>/<model>[#paid]`). */
export type ServerBillingClasses = Record<string, BillingClass>;
const BILLING_CLASS_IDS = new Set<string>(["free", "subscription", "paid", "local"]);

export function parseServerBillingClasses(raw: unknown): ServerBillingClasses {
  if (!raw || typeof raw !== "object") return {};
  return Object.fromEntries(Object.entries(raw as Record<string, unknown>).filter(([, value]) => typeof value === "string" && BILLING_CLASS_IDS.has(value))) as ServerBillingClasses;
}

/** The key the server uses for a route in `billing_classes` (model_roles_service.model_roles_view). */
export function serverBillingKey(route: BillingRoute & { pool_id?: string }): string {
  if (route.kind === "pool") return `pool/${route.pool_id ?? ""}`;
  return `${route.provider ?? ""}/${route.model ?? ""}${route.billing === "paid" ? "#paid" : ""}`;
}

/**
 * Billing shown for a route the server runs with its route mark applied (role table routes, model-routing class
 * routes): the server's own class when `billing_classes` has the route, otherwise the same rule the server uses
 * (OpenAI / OpenRouter follow the mark, others the Free Team credential that pays).
 */
export function displayRouteBilling(route: BillingRoute & { pool_id?: string }, context: BillingContext, server?: ServerBillingClasses | null): BillingClass {
  const normalized = route.kind === "pool" ? route : { ...route, provider: (route.provider ?? "").trim().toLowerCase(), model: (route.model ?? "").trim() };
  if (normalized.kind !== "pool" && normalized.provider === "hiapi") return savedRouteBillingClass(normalized, context);
  return server?.[serverBillingKey(normalized)] ?? savedRouteBillingClass(normalized, context);
}

/**
 * Billing shown for 相談 (Cloud Advisor); null while it is turned off, since it then never runs. The advisor does
 * not apply a route mark or the Free Team quota: its OpenAI request is billed by the app-wide OpenAI billing mode,
 * which is 従量課金 unless the complimentary incentive is set, so it is shown as paid rather than hiding a charge.
 */
export function advisorBillingClass(advisor: { mode?: string | null; provider?: string | null; model?: string | null }, context: BillingContext): BillingClass | null {
  if (!advisor.mode || advisor.mode === "disabled") return null;
  const provider = (advisor.provider || "openai").trim().toLowerCase();
  if (provider === "chatgpt-web") return "subscription";
  if (provider === "openai") return "paid";
  return routeBillingClass(provider, advisor.model ?? "", context);
}

/** Free quota left for a route, as short text; null when it is not quota-backed. */
export function freeQuotaText(provider: string, model: string, context: BillingContext): string | null {
  const pools = context.freeRoutes.get(routeKey(provider, model));
  if (!pools?.length) return null;
  return quotaPoolAmount(pools.find(item => item.stop_reason) ?? pools[0]);
}

/** Free Team quota metrics (`metric_type`) in words. */
export const QUOTA_METRIC_LABELS: Record<string, string> = {
  rpm: "1分の回数", rpd: "1日の回数", tpm: "1分のトークン", total_tokens: "トークン数", usd: "金額（USD）", concurrency: "同時実行数",
};
const METRIC_LABELS = QUOTA_METRIC_LABELS;
/** Unit after a remaining amount: 「残 809 回」「残 9.3M トークン」「残 1 枠」. */
const METRIC_UNITS: Record<string, string> = { rpm: " 回", rpd: " 回", tpm: " トークン", total_tokens: " トークン", concurrency: " 枠" };

/** Free Team credential `billing_mode` in words. */
export const BILLING_MODE_LABELS: Record<string, string> = {
  complimentary: "OpenAI の無料枠", free_tier: "無料枠", promo_credit: "プロモーションクレジット", subscription_cli: "サブスク（CLI）", paid: "従量課金",
};

/** Free Team credential / candidate / quota `status` in words. */
export const FREE_TEAM_STATUS_LABELS: Record<string, string> = {
  ready: "使える", active: "使える", ok: "使える", cooldown: "一時停止中", needs_attention: "要確認", unavailable: "使えない",
  exhausted: "使い切り", disabled: "無効", not_configured: "未設定", unconfigured: "未設定", stale: "古い値", unknown: "不明", failed: "失敗",
};
export function freeTeamStatusLabel(status: string | null | undefined): string | null {
  const value = String(status ?? "").trim();
  if (!value) return null;
  if (value.startsWith("error")) return "取得失敗";
  return FREE_TEAM_STATUS_LABELS[value] ?? null;
}

/** Free Team / OpenAI confirmation `stop_reason` codes in words. */
export const FREE_TEAM_STOP_REASON_LABELS: Record<string, string> = {
  confirmation_revoked: "確認記録が失効済みです",
  confirmation_credential_changed: "資格情報が確認記録から変更されています",
  complimentary_unverified: "無料枠の対象資格・登録・Projectが未確認",
  complimentary_not_enabled: "無料枠の確認済み設定が無効",
  complimentary_verification_expired: "無料枠の確認情報が期限切れ",
  complimentary_tier_unverified: "対象の利用 Tier が未確認",
  complimentary_model_unverified: "無料枠の対象モデルが未確認",
  credential_project_unverified: "実行資格情報・Projectが未確認",
  complimentary_endpoint_unverified: "OpenAI API接続先が未確認",
  billing_scope_unverified: "請求先の組織が未確認",
  billing_scope_mismatch: "共有台帳の請求先の組織が設定と一致しません",
  billing_scope_unbound_usage: "既存の使用量の請求先の組織が未確認",
  billing_scope_unmapped_usage: "中央使用量に組織scopeが未確定の記録があります",
  usage_ledger_not_ready: "中央使用量台帳が準備されていません",
  budget_insufficient: "リクエストの最大予約量を確保できません",
  budget_exhausted: "日次予算を使い切りました",
  exhausted: "日次予算を使い切りました",
  disabled: "無効",
  provider_disabled: "提供元が無効",
  gemini_promo_ledger_unverified: "Gemini のプロモーションクレジットの台帳が未確認",
  gemini_promo_hold_unverified: "Gemini のプロモーションクレジットの確保が未確認",
  gemini_promo_reservation_unverified: "Gemini のプロモーションクレジットの予約が未確認",
  gemini_promo_quota_invalid: "Gemini のプロモーションクレジットの上限設定が不正",
  gemini_promo_scope_mismatch: "Gemini のプロモーションクレジットの台帳の区分が一致しません",
};
export const stopReasonLabel = (code: string | null | undefined): string | null => code ? FREE_TEAM_STOP_REASON_LABELS[code] ?? null : null;

/** OpenAI usage tiers (usage_tier) in words. */
export const USAGE_TIER_LABELS: Record<string, string> = { tier_3_plus: "Tier 3 以上", tier_1_2: "Tier 1〜2" };

/** Free Team pools of the default template (src/services/free_team_defaults.py), in words; others keep their id. */
export const FREE_TEAM_POOL_LABELS: Record<string, string> = {
  coordinator: "司令塔", heavy: "重い処理", light: "軽い処理", coding: "コード", "tool-executor": "ツール実行", vision: "画像認識",
};

/** A timestamp as Japanese local date and time (2026/11/19 16:05); the input as is when it is not a date. */
export function formatJaDateTime(value: string | null | undefined): string | null {
  if (!value) return null;
  const time = Date.parse(value);
  if (!Number.isFinite(time)) return value;
  return new Intl.DateTimeFormat("ja-JP", { year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit" }).format(new Date(time));
}

/**
 * Display names for Free Team quota pools, from the data that owns them: the one model that draws on the pool
 * (provider · model label from the catalog), else the credential's display_name. Pools that would share a name
 * get their metric appended. null means no name can be derived; show the id instead (small and muted).
 */
export function quotaPoolNames(
  pools: FreeTeamQuotaPool[],
  credentials: FreeTeamCredential[],
  candidates: FreeTeamCandidate[],
  labelOf: (provider: string, model: string) => { provider: string | null; model: string | null },
): Map<string, string | null> {
  const base = new Map<string, string | null>();
  for (const pool of pools) {
    const users = candidates.filter(candidate => candidate.enabled !== false && candidate.quota_pool_ids?.includes(pool.id));
    const single = users.length === 1 ? labelOf(users[0].provider, users[0].model) : null;
    const credential = credentials.find(item => item.id === pool.credential_profile_id)?.display_name?.trim();
    // One model draws on it: name it after that model (catalog names, else the provider name and the model id).
    base.set(pool.id, single ? `${single.provider ?? providerLabel(users[0].provider)} · ${single.model ?? users[0].model}` : credential || null);
  }
  const counts = new Map<string, number>();
  for (const name of base.values()) if (name) counts.set(name, (counts.get(name) ?? 0) + 1);
  return new Map(pools.map(pool => {
    const name = base.get(pool.id) ?? null;
    const metric = pool.metric_type ? METRIC_LABELS[pool.metric_type] ?? pool.metric_type : null;
    return [pool.id, name && (counts.get(name) ?? 0) > 1 && metric ? `${name}（${metric}）` : name];
  }));
}

const METRIC_ORDER = ["rpd", "rpm", "tpm", "total_tokens", "usd", "concurrency"];

/** Quota pools in one order on every page: by display name (id when it has none), then 1日 before 1分. */
export function sortQuotaPools<T extends FreeTeamQuotaPool>(pools: T[], names: Map<string, string | null>): T[] {
  const base = (pool: T) => (names.get(pool.id) ?? pool.id).replace(/（[^）]*）$/, "");
  const rank = (pool: T) => { const index = METRIC_ORDER.indexOf(pool.metric_type ?? ""); return index < 0 ? METRIC_ORDER.length : index; };
  return [...pools].sort((a, b) => base(a).localeCompare(base(b), "ja") || rank(a) - rank(b) || a.id.localeCompare(b.id));
}

/** What is left in a quota pool, always 「残」 with the metric's unit (残 9.3M トークン / 残 809 回 / 残 $9.5); null when it has no number. */
export function quotaPoolAmount(pool: FreeTeamQuotaPool): string | null {
  if (pool.stop_reason) return "停止中";
  if (typeof pool.available !== "number") return null;
  return `残 ${formatQuotaAmount(pool.available, pool.metric_type)}`;
}

/**
 * An amount of a quota metric in the one format used everywhere: compact number with the metric's unit
 * (9.3M トークン / 809 回 / 1 枠 / $9.5). quotaPoolAmount puts 「残」 in front of it.
 */
export function formatQuotaAmount(value: number, metric: string | null | undefined): string {
  if (metric === "usd") return `$${compactNumber(value)}`;
  return `${compactNumber(value)}${METRIC_UNITS[metric ?? ""] ?? ""}`;
}

export function compactNumber(value: number): string {
  if (value >= 1_000_000) return `${Math.round(value / 100_000) / 10}M`;
  if (value >= 1_000) return `${Math.round(value / 100) / 10}k`;
  return String(Math.round(value * 100) / 100);
}

/**
 * How a picker labels one model route, from one source for every picker (display only; it never changes which
 * routes `expandBillingChoices` offers). The server's own rule is `api_route_allowed`: OpenAI / OpenRouter follow the
 * route's 課金 mark; every other direct API (Gemini, DeepSeek, DeepInfra, Kimi ...) has no free tier of its own and
 * runs only while that provider's 課金 allows it. So those are 「許可が要る提供元」, not 従量課金, unless the Free Team
 * credential for the route is free (then 無料枠, as the 言語モデル page shows).
 *
 * - `id`: the class (`gated` = a provider that needs permission).
 * - `label`: the group word, used as 「<提供元> · <label>」.
 * - `allowed`: false only for a route the server will not run (paid mark / gated provider while its 課金 is 「無料枠だけ」);
 *   `permissions` unknown (null) never blocks.
 * - `reason`: why it is not allowed, for a disabled row.
 */
export type RouteDisplayClass = { id: BillingClass | "gated" | "app"; label: string; allowed: boolean; reason: string | null };
export const GATED_LABEL = "許可が要る提供元";
/** Group order of the classes in a picker. */
export const ROUTE_DISPLAY_ORDER: RouteDisplayClass["id"][] = ["free", "subscription", "local", "app", "gated", "paid"];
const APP_PROVIDERS = new Set(["grok-bot", "muse-remote", "gpt-dots", "cue", "pickle"]);

export function modelRouteDisplayClass(
  route: BillingRoute & { pool_id?: string },
  options: { permissions?: ProviderBilling | null; context?: BillingContext | null; server?: ServerBillingClasses | null } = {},
): RouteDisplayClass {
  const { permissions = null, context = null, server = null } = options;
  if (route.kind === "pool") return { id: "free", label: BILLING_LABELS.free, allowed: true, reason: null };
  const provider = (route.provider ?? "").trim().toLowerCase();
  const model = (route.model ?? "").trim();
  const known = server?.[serverBillingKey({ ...route, provider, model })];
  if (provider === "hiapi") {
    const free = route.billing === "free" && route.campaign === "hiapi-bf2026" && model === "deepseek-v4.1-flash";
    const allowed = free || (permissions ? paidPermitted(provider, permissions) : false);
    return { id: free ? "free" : "paid", label: BILLING_LABELS[free ? "free" : "paid"], allowed, reason: allowed ? null : "従量課金の許可が必要です" };
  }
  const ok = (id: RouteDisplayClass["id"], label: string): RouteDisplayClass => ({ id, label, allowed: true, reason: null });
  if (hasRouteBilling(provider)) {
    const billing = routeBillingOf({ ...route, provider }) ?? "free";
    // An OpenAI 無料枠 route on a model the free quota does not cover (or before that is known) is closed whatever
    // the permissions say; the other checks wait for the permissions.
    const openAiFreeReason = provider === "openai" && billing === "free" ? openAiFreeRouteReason(model) : null;
    const blocked = Boolean(openAiFreeReason) || (permissions ? routeBillingBlocked({ ...route, provider, model }, permissions) : false);
    const id = known === "paid" || known === "free" ? known : billing;
    const reason = !blocked
      ? null
      : openAiFreeReason ?? (billing === "paid" ? "課金が「無料枠だけ」のため使えません" : "この OpenRouter のモデルは無料枠では使えません");
    return { id, label: BILLING_LABELS[id], allowed: !blocked, reason };
  }
  if (provider === "routing-profile" || provider === "routing_profile") return ok("free", BILLING_LABELS.free);
  if (LOCAL_PROVIDERS.has(provider) || provider === "llama-cpp") return ok("local", BILLING_LABELS.local);
  if (provider.endsWith("-cli")) return ok("subscription", BILLING_LABELS.subscription);
  if (APP_PROVIDERS.has(provider)) return ok("app", "アプリ");
  if (known === "free" || context?.freeRoutes.has(routeKey(provider, model))) return ok("free", BILLING_LABELS.free);
  const permitted = permissions ? paidPermitted(provider, permissions) : true;
  return { id: "gated", label: GATED_LABEL, allowed: permitted, reason: permitted ? null : "この提供元の課金が「無料枠だけ」のため使えません" };
}
