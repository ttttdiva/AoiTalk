import type { ModelRoute } from "@/lib/model-roles-api";
import { expandBillingChoices, hiddenPaidProviders, modelRouteDisplayClass, routeBillingSuffix, type BillingContext, type ProviderBilling, type RouteDisplayClass } from "@/lib/model-role-billing";
import { isChatUsableModel, uniqueBy } from "@/lib/model-purpose";
import type { PickerModel } from "@/lib/model-picker";
import { poolNames, type Catalog } from "./agent-map-model";

export type ModelChoice = { route: ModelRoute; label: string; providerLabel: string; modelLabel: string; display: RouteDisplayClass };
/** The free and the paid route of the same OpenAI / OpenRouter model are different routes. */
export function routeKey(route: ModelRoute): string { return route.kind === "pool" ? JSON.stringify(["pool", route.pool_id]) : JSON.stringify(["llm", route.provider, route.model, ...(route.billing === "paid" ? ["paid"] : [])]); }
/**
 * Chat-capable providers: the catalog's providers plus `chat_providers`, which only lists the Chat providers that
 * are not connected yet (using it alone left every picker without models).
 */
const allProviders = (catalog: Catalog | null) => {
  const providers = catalog?.providers ?? [];
  return [...providers, ...(catalog?.chat_providers ?? []).filter(extra => !providers.some(provider => provider.id === extra.id))];
};
const chatProviders = (catalog: Catalog | null) => allProviders(catalog).filter(provider =>
  !provider.disabled && !provider.unavailable && provider.chat_status?.selectable !== false);
/**
 * Every route a picker offers: OpenAI / OpenRouter models as 「（無料枠）」 and 「（従量課金）」 routes, the paid ones
 * after all free ones and only while `permissions` allows that provider's paid routes.
 */
export function modelChoices(catalog: Catalog | null, pools: string[] = [], permissions?: ProviderBilling | null, context?: BillingContext | null): ModelChoice[] {
  const models = chatProviders(catalog).flatMap(provider => (provider.chat_models ?? provider.available_models ?? provider.models).filter(isChatUsableModel).map(model => ({ provider, model })));
  const norm = (value: string) => value.trim().toLowerCase();
  // 同じ経路は1度だけ。providers と chat_providers の両方、または chat_models と models の両方に同じモデルがあっても重ねない
  // （担当 ID の違いで漏れないよう、表示名の提供元でも同じ鍵を取る）。
  const unique = uniqueBy(uniqueBy(expandBillingChoices(models, item => item.provider.id, item => item.model.id, permissions), ({ item, billing }) => `${norm(item.provider.id)}|${norm(item.model.id)}|${billing ?? ""}`), ({ item, billing }) => `${norm(item.provider.label)}|${norm(item.model.id)}|${billing ?? ""}`);
  const options = unique.map(({ item: { provider, model }, billing }) => {
    const route: ModelRoute = { kind: "llm", provider: provider.id, model: model.id, ...(billing === "paid" ? { billing: "paid" as const } : {}) };
    const modelLabel = model.label || model.id;
    return { route, label: `${provider.label} · ${modelLabel}${routeBillingSuffix(route)}`, providerLabel: provider.label, modelLabel, display: modelRouteDisplayClass(route, { permissions, context }) };
  });
  return [...options, ...pools.map(id => ({ route: { kind: "pool" as const, pool_id: id }, label: `Free Team · ${poolNames[id] ?? id}`, providerLabel: "Free Team", modelLabel: poolNames[id] ?? id, display: modelRouteDisplayClass({ kind: "pool", pool_id: id }) }))];
}
/** OpenAI / OpenRouter whose paid routes a picker left out (課金 is 「無料枠だけ」), for the 「許可する」 link. */
export function hiddenPaid(catalog: Catalog | null, permissions: ProviderBilling | null | undefined): string[] {
  return hiddenPaidProviders(chatProviders(catalog).map(provider => ({ id: provider.id, models: (provider.chat_models ?? provider.available_models ?? provider.models).filter(isChatUsableModel).map(model => model.id) })), permissions);
}
/** A picker entry for a choice: the row is the bare model name, the trigger 「提供元 · モデル（区分）」. */
export function choicePickerModel(choice: ModelChoice, extra: Partial<PickerModel> = {}): PickerModel {
  const route = choice.route;
  return { value: routeKey(route), modelId: route.kind === "pool" ? route.pool_id : route.model ?? undefined, model: choice.modelLabel, providerLabel: route.kind === "pool" ? "Free Team の共有枠" : choice.providerLabel, display: choice.display, ...extra };
}
export const roundWeeklyHours = (value: number) => Math.round(value * 10) / 10;
