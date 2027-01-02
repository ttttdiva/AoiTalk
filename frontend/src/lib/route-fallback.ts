/**
 * 「代わりの経路で答えた」の表示: an assistant message's `metadata.route_fallback` (set by the server when the chosen
 * route failed and the reply came from the configured fallback) as the words and the 課金 mark the chat shows under
 * the reply. Names come from the same functions as the chat model picker; nothing is translated.
 */
import { modelDisplayName, pickerProviderLabel, type PickerCatalogModel, type PickerCatalogProvider } from "@/lib/chat-model-picker";
import { modelRouteDisplayClass, type BillingContext, type RouteDisplayClass } from "@/lib/model-role-billing";

/**
 * `group` (the agent's route only): "primary" when the reply came from the agent's usual routes, "fallback" when every
 * usual one failed and a 予備 answered. `tools: false`: the route that answered cannot use AoiTalk's tools (Grok Bot).
 */
export type RouteFallbackEnd = { provider: string; model: string; billing?: "paid"; group?: "primary" | "fallback"; tools?: false };
export type RouteFallback = { from: RouteFallbackEnd; to: RouteFallbackEnd; reason: string | null };

type CatalogProviderLike = PickerCatalogProvider & { models?: PickerCatalogModel[]; chat_models?: PickerCatalogModel[] };

const REASON_LABELS: Record<string, string> = { rate_limited: "利用が集中", quota_exhausted: "枠の上限" };

function endOf(value: unknown): RouteFallbackEnd | null {
  if (!value || typeof value !== "object" || Array.isArray(value)) return null;
  const { provider, model, billing, group, tools } = value as Record<string, unknown>;
  if (typeof provider !== "string" || !provider.trim() || typeof model !== "string" || !model.trim()) return null;
  return {
    provider: provider.trim(),
    model: model.trim(),
    ...(billing === "paid" ? { billing: "paid" as const } : {}),
    ...(group === "primary" || group === "fallback" ? { group } : {}),
    ...(tools === false ? { tools: false as const } : {}),
  };
}

/** The fallback a message records, or null when it has none (or the record is not readable). */
export function routeFallbackOf(metadata: unknown): RouteFallback | null {
  if (!metadata || typeof metadata !== "object") return null;
  const raw = (metadata as { route_fallback?: unknown }).route_fallback;
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return null;
  const record = raw as Record<string, unknown>;
  const from = endOf(record.from);
  const to = endOf(record.to);
  if (!from || !to) return null;
  const reason = typeof record.reason === "string" && record.reason.trim() ? record.reason.trim() : null;
  return { from, to, reason };
}

/** 「提供元 · モデル」 as the model picker names them (catalog names, else the known provider name and the model id). */
export function routeFallbackEndLabel(end: RouteFallbackEnd, providers?: readonly CatalogProviderLike[] | null): string {
  const list = [...(providers ?? [])];
  const entry = list.find((item) => item.id.trim().toLowerCase() === end.provider.toLowerCase());
  const providerName = pickerProviderLabel(entry ?? { id: end.provider }, list.length ? list : undefined);
  const model = [...(entry?.chat_models ?? []), ...(entry?.models ?? [])].find((item) => item.id === end.model);
  const modelName = model ? modelDisplayName(model) : end.model;
  return [providerName, modelName].filter(Boolean).join(" · ");
}

/** 「（利用が集中）」 for a known reason; empty otherwise. */
export function routeFallbackReasonSuffix(reason: string | null): string {
  const label = reason ? REASON_LABELS[reason] : undefined;
  return label ? `（${label}）` : "";
}

/** The sentence under the reply. */
export function routeFallbackSentence(fallback: RouteFallback, providers?: readonly CatalogProviderLike[] | null): string {
  const to = routeFallbackEndLabel(fallback.to, providers);
  const head = fallback.to.group === "fallback"
    ? `通常のモデルがすべて応答できなかったため、予備の ${to} で答えました`
    : `${routeFallbackEndLabel(fallback.from, providers)} が応答できなかったため、${to} で答えました`;
  const tools = fallback.to.tools === false ? "（この答えでは AoiTalk の道具を使えませんでした）" : "";
  return `${head}${routeFallbackReasonSuffix(fallback.reason)}${tools}`;
}

/** The 課金 class of the route that answered, by the rule every model picker uses. */
export function routeFallbackDisplayClass(fallback: RouteFallback, context?: BillingContext | null): RouteDisplayClass {
  return modelRouteDisplayClass({ kind: "llm", provider: fallback.to.provider, model: fallback.to.model, ...(fallback.to.billing ? { billing: fallback.to.billing } : {}) }, { context: context ?? null });
}
