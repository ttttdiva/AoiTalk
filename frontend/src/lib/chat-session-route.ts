import type { LlmModelCatalogResponse } from "@/lib/chat-api";
import { defaultModeForOptions } from "@/components/settings/llm-model-section-types";
import type { SessionMainRoute } from "@/lib/chat-llm-settings";
import { hasRouteBilling, routeBillingSuffix } from "@/lib/model-role-billing";

/** `billing: "paid"` is the 従量課金 route of OpenAI / OpenRouter; the free route has no billing key. */
export type RouteFragment = {
  provider?: string;
  model?: string;
  effort?: string;
  billing?: "paid";
};

export type ResolvedUnderlyingRoute = {
  provider: string;
  model: string;
  effort: string;
  billing?: "paid";
};

type NullableRouteFields = {
  provider?: string | null;
  model?: string | null;
  effort?: string | null;
  billing?: string | null;
};

const STRICT_RUNTIME_PROVIDERS = new Set([
  "openai_compatible_local",
  "ollama",
  "sglang",
]);

export function normalizeRouteFragment(
  route: SessionMainRoute | RouteFragment | NullableRouteFields | null | undefined,
): RouteFragment {
  const raw = route ?? {};
  const provider = typeof raw.provider === "string" ? raw.provider.trim().toLowerCase() : "";
  return {
    provider,
    model: typeof raw.model === "string" ? raw.model.trim() : "",
    effort: typeof raw.effort === "string" ? raw.effort.trim() : "",
    // Only OpenAI / OpenRouter have a paid route; the free route carries no billing key.
    ...(raw.billing === "paid" && hasRouteBilling(provider) ? { billing: "paid" as const } : {}),
  };
}

function billingField(route: RouteFragment): { billing?: "paid" } {
  return route.billing === "paid" ? { billing: "paid" } : {};
}

export function getModelEffortOptionsFromCatalog(
  catalog: LlmModelCatalogResponse | null | undefined,
  provider: string,
  model: string,
): string[] {
  const normalizedProvider = provider.trim().toLowerCase();
  const normalizedModel = model.trim();
  if (!normalizedProvider || !normalizedModel) return [];
  const providerEntry = catalog?.providers?.find((item) => item.id === normalizedProvider);
  const modelCatalog = Array.isArray(providerEntry?.chat_models)
    ? providerEntry.chat_models
    : providerEntry &&
        !STRICT_RUNTIME_PROVIDERS.has(providerEntry.id.trim().toLowerCase())
      ? providerEntry.models
      : undefined;
  const modelEntry = modelCatalog?.find((item) => item.id === normalizedModel);
  if (normalizedProvider === "openai_compatible_local") {
    const modelAlwaysThinking =
      modelEntry?.thinking_mode?.trim().toLowerCase() === "always" ||
      modelEntry?.runtime_profile?.thinking_mode?.trim().toLowerCase() === "always" ||
      (modelEntry?.reasoning_effort_default?.trim().toLowerCase() === "always" &&
        modelEntry.reasoning_effort_options?.length === 1 &&
        modelEntry.reasoning_effort_options[0]?.trim().toLowerCase() === "always");
    if (modelAlwaysThinking) return ["always"];
    const modelHasProfileContract = Boolean(
      modelEntry?.reasoning_effort_default && modelEntry?.reasoning_effort_wire,
    );
    if (modelHasProfileContract) return modelEntry?.reasoning_effort_options ?? [];
    // Provider settings describe the configured model, not every served
    // model.  Once a target entry exists, keep its own (possibly generic)
    // contract authoritative instead of borrowing the current model's
    // always-thinking fallback.
    if (modelEntry) return [];
    const settingsModel = providerEntry?.configured_model?.trim();
    if (settingsModel !== normalizedModel) return [];
    const settings = providerEntry?.settings;
    const settingsAlwaysThinking =
      settings?.reasoning_effort_default?.trim().toLowerCase() === "always" &&
      settings.reasoning_effort_options?.length === 1 &&
      settings.reasoning_effort_options[0]?.trim().toLowerCase() === "always";
    if (settingsAlwaysThinking) return ["always"];
    const settingsHaveProfileContract = Boolean(
      settings?.reasoning_effort_default && settings?.reasoning_effort_wire,
    );
    return settingsHaveProfileContract ? settings?.reasoning_effort_options ?? [] : [];
  }
  return modelEntry?.reasoning_effort_options ?? [];
}

export function hasExplicitSessionRoute(route: SessionMainRoute | RouteFragment | null | undefined): boolean {
  const normalized = normalizeRouteFragment(route);
  return Boolean(normalized.provider && normalized.model);
}

export type UnderlyingRouteContext = {
  sessionId?: string | null;
  mainRoute?: SessionMainRoute | RouteFragment | NullableRouteFields | null;
  newChatEffectiveMain?: NullableRouteFields | null;
  sessionEffectiveMain?: NullableRouteFields | null;
  runtimeProvider?: string | null;
  runtimeModel?: string | null;
  /** Runtime route is generation-safe only when the caller has verified a served model proof. */
  runtimeRouteReady?: boolean;
};

function resolveRouteFromAuthoritativeSources(
  context: UnderlyingRouteContext,
): ResolvedUnderlyingRoute | null {
  const routeFromSettings = normalizeRouteFragment(context.mainRoute);
  const isNewChat = !context.sessionId;
  const effectiveMain = normalizeRouteFragment(
    isNewChat ? context.newChatEffectiveMain : context.sessionEffectiveMain,
  );
  // Do not synthesize a generation route by combining a partial desired
  // provider/model with fields from an older effective route.  A complete
  // explicit route wins; otherwise wait for a complete authoritative
  // session/new-chat effective route.  The display resolver may still show a
  // field-level provisional fallback, but generation must fail closed here.
  if (routeFromSettings.provider && routeFromSettings.model) {
    return {
      provider: routeFromSettings.provider,
      model: routeFromSettings.model,
      // Keep the authoritative source atomic.  An explicit provider/model
      // route must not inherit an effort value (or its free/paid kind) from
      // an older effective route.
      effort: routeFromSettings.effort || "",
      ...billingField(routeFromSettings),
    };
  }
  if (effectiveMain.provider && effectiveMain.model) {
    return {
      provider: effectiveMain.provider,
      model: effectiveMain.model,
      effort: effectiveMain.effort || "",
      ...billingField(effectiveMain),
    };
  }
  if (
    !context.sessionId &&
    !routeFromSettings.provider &&
    !routeFromSettings.model &&
    context.runtimeRouteReady &&
    context.runtimeProvider?.trim() &&
    context.runtimeModel?.trim()
  ) {
    return {
      provider: context.runtimeProvider.trim().toLowerCase(),
      model: context.runtimeModel.trim(),
      effort: "",
    };
  }
  return null;
}

/**
 * Provider / Model の表示用 route。
 *
 * session/new-chat の effective route がまだ届いていない間は runtime current を
 * provisional fallback として返す。これは UI 表示専用で、generation の authority
 * 判定には使わないこと。
 */
export function resolveDisplayedRoute(
  context: UnderlyingRouteContext,
): ResolvedUnderlyingRoute {
  const routeFromAuthoritativeSources = resolveRouteFromAuthoritativeSources(context);
  if (routeFromAuthoritativeSources) return routeFromAuthoritativeSources;

  const routeFromSettings = normalizeRouteFragment(context.mainRoute);
  const fallbackProvider = context.runtimeProvider?.trim().toLowerCase() ?? "";
  const fallbackModel = context.runtimeModel?.trim() ?? "";
  const isNewChat = !context.sessionId;
  const effectiveMain = normalizeRouteFragment(
    isNewChat ? context.newChatEffectiveMain : context.sessionEffectiveMain,
  );

  return {
    provider: routeFromSettings.provider || effectiveMain.provider || fallbackProvider,
    model: routeFromSettings.model || effectiveMain.model || fallbackModel,
    effort: routeFromSettings.effort || effectiveMain.effort || "",
  };
}

/**
 * Generation 開始に利用できる authoritative route。
 * runtime current は backend の session/new-chat settings を確認していないため、
 * provisional display には使えても generation authority には昇格させない。
 */
export function resolveGenerationReadyRoute(
  context: UnderlyingRouteContext,
): ResolvedUnderlyingRoute | null {
  return resolveRouteFromAuthoritativeSources(context);
}

/** Display and update handlers share this resolver so the new-chat effective (おまかせ) fallbacks stay aligned. */
export function resolveUnderlyingRoute(context: UnderlyingRouteContext): ResolvedUnderlyingRoute {
  const route = resolveDisplayedRoute(context);
  // Keep the legacy helper's effort contract for update handlers. Displayed
  // effort is resolved separately by resolveDisplayedEffort (which can include
  // the effective settings envelope).
  return {
    ...route,
    effort: normalizeRouteFragment(context.mainRoute).effort ?? "",
  };
}

export function resolveDisplayedEffort(
  context: UnderlyingRouteContext & { freeTeamActive?: boolean },
): string {
  if (context.freeTeamActive) return "";
  const routeEffort = normalizeRouteFragment(context.mainRoute).effort;
  if (routeEffort) return routeEffort;
  if (context.sessionId) {
    return context.sessionEffectiveMain?.effort?.trim() ?? "";
  }
  const newChatMain = context.newChatEffectiveMain;
  if (newChatMain?.provider?.trim() || newChatMain?.model?.trim()) {
    return newChatMain.effort?.trim() ?? "";
  }
  return "";
}

export function formatRouteLabel(provider: string, model: string): string {
  if (!provider && !model) return "";
  if (!provider) return model;
  if (!model) return provider;
  return `${provider} / ${model}`;
}

type RouteLabelProvider = { id: string; label?: string; models?: { id: string; label?: string }[]; chat_models?: { id: string; label?: string }[] };

/** 「提供元の名前 · モデルの名前」: the catalog's display names when it has them, the ids otherwise. */
export function formatRouteDisplayLabel(provider: string, model: string, providers?: readonly RouteLabelProvider[] | null): string {
  if (!provider && !model) return "";
  const entry = providers?.find((item) => item.id.trim().toLowerCase() === provider.trim().toLowerCase());
  const providerName = entry?.label?.trim() || provider;
  const modelEntry = [...(entry?.chat_models ?? []), ...(entry?.models ?? [])].find((item) => item.id === model);
  const modelName = modelEntry?.label?.trim() || model;
  return [providerName, modelName].filter(Boolean).join(" · ");
}

/** `provider / model` plus 「（無料枠）」「（従量課金）」 for OpenAI / OpenRouter routes. */
export function formatRouteLabelWithBilling(route: {
  provider: string;
  model: string;
  billing?: "paid";
}, providers?: readonly RouteLabelProvider[] | null): string {
  const label = providers ? formatRouteDisplayLabel(route.provider, route.model, providers) : formatRouteLabel(route.provider, route.model);
  return label ? `${label}${routeBillingSuffix(route)}` : "";
}

export function resolveEffortForModel(
  catalog: LlmModelCatalogResponse | null | undefined,
  provider: string,
  model: string,
  previousEffort: string | undefined,
): string | undefined {
  const options = getModelEffortOptionsFromCatalog(catalog, provider, model);
  if (options.length === 0) return undefined;
  const providerEntry = catalog?.providers?.find((item) => item.id === provider.trim().toLowerCase());
  const modelCatalog = Array.isArray(providerEntry?.chat_models)
    ? providerEntry.chat_models
    : providerEntry &&
        !STRICT_RUNTIME_PROVIDERS.has(providerEntry.id.trim().toLowerCase())
      ? providerEntry.models
      : undefined;
  const modelEntry = modelCatalog?.find((item) => item.id === model.trim());
  const preferred = previousEffort?.trim()
    || modelEntry?.reasoning_effort_default
    || providerEntry?.settings?.reasoning_effort_default
    || "medium";
  return defaultModeForOptions(options, preferred);
}

/**
 * Normalize stale persisted/display effort for a model-owned always-thinking
 * contract.  This is intentionally limited to the singleton `always`
 * option, so generic local, OpenAI, Qwen, and Strata routes keep their
 * existing effort values and fallback behavior.
 */
export function normalizeAlwaysThinkingRoute(
  catalog: LlmModelCatalogResponse | null | undefined,
  route: ResolvedUnderlyingRoute | null,
): ResolvedUnderlyingRoute | null {
  if (!route) return null;
  const options = getModelEffortOptionsFromCatalog(
    catalog,
    route.provider,
    route.model,
  );
  if (options.length === 1 && options[0] === "always") {
    return route.effort === "always" ? route : { ...route, effort: "always" };
  }
  return route;
}
