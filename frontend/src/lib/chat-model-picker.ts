/**
 * The rows of the chat model picker (provider → model → 推論の強さ, left to right). Pure functions, so the
 * component only lays them out. The billing class of a row is `modelRouteDisplayClass`'s (the rule the other model
 * pickers use); this file adds no class of its own.
 */
import { providerLabel as providerLabelOf } from "@/lib/provider-labels";
import {
  ROUTE_DISPLAY_ORDER,
  billingModelValue,
  hasRouteBilling,
  modelRouteDisplayClass,
  paidPermitted,
  routeBillingVariants,
  type BillingContext,
  type ProviderBilling,
  type RouteDisplayClass,
} from "@/lib/model-role-billing";

export type PickerCatalogProvider = {
  id: string;
  label?: string;
  chat_status?: { label?: string; selectable?: boolean; message?: string };
};
export type PickerCatalogModel = { id: string; label?: string; installed?: boolean; source_label?: string };

export type ModelPickerRow = {
  /** Unique in one list: `<provider>/<model>[#paid]`. */
  key: string;
  provider: string;
  providerLabel: string;
  model: string;
  /** The model select value: `<model>` or `<model>#paid`. */
  value: string;
  billing: "paid" | null;
  name: string;
  display: RouteDisplayClass;
  disabled: boolean;
  /** Why the row cannot be chosen; null when it can. */
  reason: string | null;
};

export type ModelPickerProvider = {
  id: string;
  label: string;
  /** At least one model can be chosen. */
  usable: boolean;
  /** Why nothing can be chosen (shown under the 「使えない」 heading); null while usable. */
  reason: string | null;
};

export const PAID_LOADING_REASON = "課金の設定を読み込んでいるため、まだ選べません";
export const NO_MODELS_REASON = "使えるモデルがありません";
export const RECENT_LIMIT = 8;

/** A provider's name: the catalog label, unless it is only the id (an entry made up from a route), then the known name. */
export function pickerProviderLabel(provider: PickerCatalogProvider, providers?: PickerCatalogProvider[]): string {
  const named = (providers ?? [provider]).filter((item) => item.label?.trim() && item.label.trim() !== item.id);
  return providerLabelOf(provider.id, named);
}

/** The display name of a model: its catalog label, else its id. */
export function modelDisplayName(model: PickerCatalogModel): string {
  return model.label?.trim() || model.id;
}

/** The rows of one provider: chosen-able rows first (in ROUTE_DISPLAY_ORDER, then catalog order), then disabled ones. */
export function providerRows(
  provider: PickerCatalogProvider,
  models: PickerCatalogModel[],
  options: { permissions?: ProviderBilling | null; context?: BillingContext | null; providers?: PickerCatalogProvider[] } = {},
): ModelPickerRow[] {
  const { permissions = null, context = null } = options;
  const label = pickerProviderLabel(provider, options.providers);
  const unselectable = provider.chat_status?.selectable === false;
  const rows: ModelPickerRow[] = [];
  for (const model of models) {
    const variants: ("free" | "paid" | null)[] = hasRouteBilling(provider.id) ? routeBillingVariants(provider.id, model.id) : [null];
    for (const variant of variants) {
      const billing = variant === "paid" ? "paid" as const : null;
      const display = modelRouteDisplayClass(
        { kind: "llm", provider: provider.id, model: model.id, ...(billing ? { billing } : {}) },
        { permissions, context },
      );
      // A paid route is offered only while the provider's 課金 allows it; unknown permissions do not allow it.
      const paidReason = billing === "paid" && !paidPermitted(provider.id, permissions)
        ? permissions ? display.reason ?? "課金が「無料枠だけ」のため使えません" : PAID_LOADING_REASON
        : null;
      const reason = unselectable
        ? provider.chat_status?.message?.trim() || `${label} は会話に使えません`
        : paidReason ?? (display.allowed ? null : display.reason);
      rows.push({
        key: `${provider.id}/${billingModelValue(model.id, billing)}`,
        provider: provider.id,
        providerLabel: label,
        model: model.id,
        value: billingModelValue(model.id, billing),
        billing,
        name: modelDisplayName(model),
        display,
        disabled: Boolean(reason),
        reason,
      });
    }
  }
  const order = (row: ModelPickerRow) => (row.disabled ? 100 : 0) + Math.max(0, ROUTE_DISPLAY_ORDER.indexOf(row.display.id));
  return rows.map((row, index) => ({ row, index })).sort((a, b) => order(a.row) - order(b.row) || a.index - b.index).map(({ row }) => row);
}

/** The provider column: usable providers first (catalog order), then the others with the reason. */
export function pickerProviders(
  providers: PickerCatalogProvider[],
  rowsOf: (provider: PickerCatalogProvider) => ModelPickerRow[],
): ModelPickerProvider[] {
  const entries = providers.map((provider, index) => {
    const rows = rowsOf(provider);
    const usable = provider.chat_status?.selectable !== false && rows.some((row) => !row.disabled);
    const reason = usable
      ? null
      : provider.chat_status?.selectable === false
        ? provider.chat_status.label?.trim() || "接続されていません"
        : rows.length === 0
          ? NO_MODELS_REASON
          : rows.find((row) => row.reason)?.reason ?? NO_MODELS_REASON;
    return { entry: { id: provider.id, label: pickerProviderLabel(provider, providers), usable, reason }, index };
  });
  return entries.sort((a, b) => Number(b.entry.usable) - Number(a.entry.usable) || a.index - b.index).map(({ entry }) => entry);
}

/** NFKC + lower case, so full-width 「ｇｅｍｉｎｉ」 matches "Gemini". */
export function normalizeSearchText(text: string): string {
  return text.normalize("NFKC").toLowerCase();
}

/** Rows whose model name, id or provider name contains every word of the query (NFKC, case-insensitive). */
export function searchRows(rows: ModelPickerRow[], query: string, limit = 200): ModelPickerRow[] {
  const words = normalizeSearchText(query).trim().split(/\s+/).filter(Boolean);
  if (!words.length) return rows;
  const matches = rows.filter((row) => {
    const haystack = normalizeSearchText(`${row.name} ${row.model} ${row.providerLabel}`);
    return words.every((word) => haystack.includes(word));
  });
  const ordered = [...matches.filter((row) => !row.disabled), ...matches.filter((row) => row.disabled)];
  return ordered.slice(0, limit);
}

/** The rows that number keys 1〜9 pick: the first nine that can be chosen, in list order. */
export function shortcutRows(rows: ModelPickerRow[]): ModelPickerRow[] {
  return rows.filter((row) => !row.disabled).slice(0, 9);
}

/** Hues kept apart for the providers the app knows; any other provider gets one from its id. */
const PROVIDER_HUES: Record<string, number> = {
  openai: 175, openrouter: 30, gemini: 215, "codex-cli": 135, "claude-cli": 5, "claude-code": 5, "antigravity-cli": 265,
  "grok-cli": 345, "grok-bot": 320, "muse-remote": 290, "routing-profile": 100, openai_compatible_local: 60, ollama: 80,
  deepseek: 240, deepinfra: 195, kimi: 305, "gpt-dots": 155, "chatgpt-web": 160, sglang: 45, "llama-cpp": 70, llama_cpp: 70,
  lmstudio: 250, mage_vl: 310,
};

/** A stable hue per provider so the round marks stay apart (OpenAI / OpenRouter / Ollama share 「O」). */
export function providerHue(id: string): number {
  const key = id.trim().toLowerCase();
  if (Object.hasOwn(PROVIDER_HUES, key)) return PROVIDER_HUES[key];
  let hash = 0;
  for (const char of id.trim().toLowerCase()) hash = (hash * 31 + char.charCodeAt(0)) >>> 0;
  return hash % 360;
}

// ---- 最近使った -------------------------------------------------------------------------------------------

export type RecentRoute = { provider: string; model: string; billing?: "paid" };

const recentKey = (scope: string | null | undefined) => `aoitalk:chat-model-recent:v1:${scope || "_"}`;
const sameRoute = (a: RecentRoute, b: RecentRoute) =>
  a.provider.trim().toLowerCase() === b.provider.trim().toLowerCase() && a.model === b.model && (a.billing ?? null) === (b.billing ?? null);

/** The routes this user picked last, newest first (at most eight). Browser storage only; empty when it cannot be read. */
export function readRecentRoutes(scope: string | null | undefined): RecentRoute[] {
  try {
    const raw = JSON.parse(globalThis.localStorage?.getItem(recentKey(scope)) ?? "[]");
    if (!Array.isArray(raw)) return [];
    return raw
      .filter((item): item is RecentRoute => Boolean(item) && typeof item.provider === "string" && typeof item.model === "string" && item.provider !== "" && item.model !== "")
      .map((item) => ({ provider: item.provider, model: item.model, ...(item.billing === "paid" ? { billing: "paid" as const } : {}) }))
      .slice(0, RECENT_LIMIT);
  } catch {
    return [];
  }
}

/** Puts `route` first, drops its older copy, keeps eight. */
export function withRecentRoute(list: RecentRoute[], route: RecentRoute): RecentRoute[] {
  const entry: RecentRoute = { provider: route.provider, model: route.model, ...(route.billing === "paid" ? { billing: "paid" } : {}) };
  return [entry, ...list.filter((item) => !sameRoute(item, entry))].slice(0, RECENT_LIMIT);
}

export function recordRecentRoute(scope: string | null | undefined, route: RecentRoute): RecentRoute[] {
  const next = withRecentRoute(readRecentRoutes(scope), route);
  try {
    globalThis.localStorage?.setItem(recentKey(scope), JSON.stringify(next));
  } catch {
    // Storage may be unavailable (private window); the list then lasts for this page only.
  }
  return next;
}

/** The recent routes that are still offered, as their rows (a route that left the catalog is skipped). */
export function recentRows(recent: RecentRoute[], rowsOf: (provider: string) => ModelPickerRow[]): ModelPickerRow[] {
  const rows: ModelPickerRow[] = [];
  for (const route of recent) {
    const row = rowsOf(route.provider).find((item) => item.model === route.model && (item.billing ?? null) === (route.billing ?? null));
    if (row) rows.push(row);
  }
  return rows;
}
