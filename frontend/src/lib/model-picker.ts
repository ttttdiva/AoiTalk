import type { SearchableSelectGroup, SearchableSelectOption } from "@/components/ui/searchable-select";
import { providerLabel as providerLabelOf } from "@/lib/provider-labels";
import { ROUTE_DISPLAY_ORDER, hasRouteBilling, modelRouteDisplayClass, routeBillingVariants, type BillingContext, type ProviderBilling, type RouteDisplayClass } from "@/lib/model-role-billing";

/** One model route in a picker. The row shows only `model`; the closed trigger shows 「提供元 · モデル（区分）」. */
export type PickerModel = {
  value: string;
  model: string;
  providerLabel: string;
  display: RouteDisplayClass;
  /** Extra reason for a row that cannot be chosen (e.g. 「未準備」); shown under the name. */
  disabledReason?: string;
  /** A short note under the name that does not block the row (e.g. an executor 「枠切れ」). */
  note?: string;
  keywords?: string[];
  /** The model id, shown next to the name when two models of one group share a name. */
  modelId?: string;
};

/** 「<提供元> · <区分>」 — the one heading format of every model picker. */
export const pickerHeading = (providerLabel: string, display: RouteDisplayClass): string => `${providerLabel} · ${display.label}`;
/** The closed trigger text: 「<提供元> · <モデル>（<区分>）」. */
export const pickerTriggerLabel = (item: Pick<PickerModel, "providerLabel" | "model" | "display">): string => `${item.providerLabel} · ${item.model}（${item.display.label}）`;

/** Groups per provider and class: free first, then the other classes in ROUTE_DISPLAY_ORDER; providers keep their order. */
export function pickerGroups(items: PickerModel[]): SearchableSelectGroup[] {
  const groups = new Map<string, { order: number; seq: number; group: SearchableSelectGroup }>();
  for (const item of items) {
    const label = pickerHeading(item.providerLabel, item.display);
    let entry = groups.get(label);
    if (!entry) {
      entry = { order: ROUTE_DISPLAY_ORDER.indexOf(item.display.id), seq: groups.size, group: { label, options: [] } };
      groups.set(label, entry);
    }
    const disabled = !item.display.allowed || Boolean(item.disabledReason);
    const option: SearchableSelectOption = {
      value: item.value,
      label: item.model,
      selectedLabel: pickerTriggerLabel(item),
      accessibleLabel: `${item.model}（${item.display.label}）`,
      disabled,
      description: [item.disabledReason, item.display.allowed ? null : item.display.reason, item.note].filter(Boolean).join(" · ") || undefined,
      keywords: item.keywords,
    };
    entry.group.options.push(option);
  }
  const ids = new Map(items.map(item => [item.value, item.modelId ?? modelIdFromValue(item.value)]));
  for (const { group } of groups.values()) {
    // Two different models with the same name (e.g. two dated previews) are told apart by their id.
    const counts = new Map<string, number>();
    for (const option of group.options) counts.set(option.label, (counts.get(option.label) ?? 0) + 1);
    for (const option of group.options) {
      const id = ids.get(option.value);
      if ((counts.get(option.label) ?? 0) > 1 && id && id !== option.label) {
        option.label = `${option.label}（${id}）`;
        option.accessibleLabel = option.accessibleLabel ? `${option.label}${option.accessibleLabel.slice(option.accessibleLabel.indexOf("（"))}` : undefined;
      }
    }
  }
  return [...groups.values()].sort((a, b) => a.order - b.order || a.seq - b.seq).map(entry => entry.group);
}

/** A model id from a picker value such as `llm:<provider>/<model>#paid`, `<provider>/<model>` or `<model>#paid`. */
function modelIdFromValue(value: string): string {
  const plain = value.replace(/^llm:/, "").replace(/#paid$/, "");
  const slash = plain.indexOf("/");
  return value.startsWith("llm:") && slash > 0 ? plain.slice(slash + 1) : plain;
}

/** Why a paid-only model cannot be chosen where only a free route can be saved. */
export const PAID_ONLY_REASON = "従量課金のモデルのため、ここでは選べません（無料枠のモデルだけ）";

/**
 * Plain model ids of one provider, for a setting that saves only `provider` + `model` (no `billing` mark, so only a
 * free route can be saved). The class is `modelRouteDisplayClass`'s: an OpenAI / OpenRouter model that has no free
 * variant (OpenRouter models other than `openrouter/free` and `*:free`) shows as 従量課金 and is disabled; a gated
 * provider is disabled while its 課金 is 「無料枠だけ」. `note` adds a muted description under the name.
 */
export function providerPickerModels(
  provider: { id: string; label?: string },
  models: { id: string; label?: string }[],
  options: { permissions?: ProviderBilling | null; context?: BillingContext | null; note?: (model: { id: string; label?: string }) => string | null | undefined } = {},
): PickerModel[] {
  const providerName = providerLabelOf(provider.id, [provider]);
  const { note, ...classOptions } = options;
  return models.map(model => {
    const display = freeRouteDisplayClass(provider.id, model.id, classOptions);
    return { value: model.id, modelId: model.id, model: model.label || model.id, providerLabel: providerName, display, note: note?.(model) ?? undefined };
  });
}

/**
 * THE rule for every place that saves only `provider` + `model` (characters, 認識・生成, Project 自動化, 接続・ローカル,
 * and the モデル tab's roles): the class the route would have when sent as a free route. `allowed: false` (with a
 * reason) means the model cannot be set there — through a picker, a palette tap, 「ここに設定」, a drop or the keyboard.
 */
export function freeRouteDisplayClass(
  providerId: string,
  modelId: string,
  options: { permissions?: ProviderBilling | null; context?: BillingContext | null } = {},
): RouteDisplayClass {
  const paidOnly = hasRouteBilling(providerId) && !routeBillingVariants(providerId, modelId).includes("free");
  const route = { kind: "llm", provider: providerId, model: modelId, ...(paidOnly ? { billing: "paid" } : {}) };
  const base = modelRouteDisplayClass(route, options);
  if (paidOnly) return { ...base, allowed: false, reason: PAID_ONLY_REASON };
  // `modelRouteDisplayClass` lets a gated provider through while its 課金 is unknown; a setting that can only be
  // sent as a free route must not, or a failed read would make a paid provider selectable.
  if (base.id === "gated" && base.allowed && !options.permissions && !options.context?.freeRoutes.has(`${providerId.trim().toLowerCase()}/${modelId.trim()}`)) {
    return { ...base, allowed: false, reason: BILLING_UNKNOWN_REASON };
  }
  return base;
}

/** Why a gated provider cannot be chosen while its 課金 could not be read. */
export const BILLING_UNKNOWN_REASON = "課金の設定を読み込めていないため、この提供元は選べません";

/** True when a free-route-only setting may take this model (see `freeRouteDisplayClass`). */
export const canSaveAsFreeRoute = (
  providerId: string,
  modelId: string,
  options: { permissions?: ProviderBilling | null; context?: BillingContext | null } = {},
): boolean => freeRouteDisplayClass(providerId, modelId, options).allowed;

export const UNLOADED_REASON = "モデルの一覧を読み込めていないため保存できません";
const EMPTY_MODEL_REASON = "モデルを選んでから保存してください";

/**
 * Why a form cannot be saved: the catalog did not load (nothing to resolve the model against), or the model is
 * empty. Never save an empty or unresolvable model. Null when it can be saved (or the form inherits).
 */
export function unsavableReason(draft: { inherit?: boolean; provider?: string; model: string; customModel: string }, catalogLoaded: boolean): string | null {
  if (draft.inherit) return null;
  if (!catalogLoaded) return UNLOADED_REASON;
  return (draft.customModel.trim() || draft.model.trim()) ? null : EMPTY_MODEL_REASON;
}
