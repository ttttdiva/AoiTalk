"use client";

import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  useSyncExternalStore,
} from "react";
import { toast } from "sonner";
import { useCurrentUserId } from "@/components/providers/swr-global-provider";
import type { RuntimeContextValue } from "@/contexts/runtime-context";
import type { LlmCatalogModelOption, LlmCatalogProvider } from "@/lib/chat-api";
import {
  fetchNewChatLlmDefaults,
  isEmptyNewChatLlmDefaults,
  fetchSessionLlmSettings,
  saveSessionLlmSettings,
  sessionSettingsRejectionMessage,
  type AutoRoute,
  type SessionLlmSettings,
  type SessionLlmSettingsResponse,
  type SessionMainRoute,
} from "@/lib/chat-llm-settings";
import {
  filterAvailableProviders,
  filterVisibleProviders,
} from "@/lib/llm-provider-visibility";
import {
  formatRouteLabelWithBilling,
  getModelEffortOptionsFromCatalog,
  hasExplicitSessionRoute,
  normalizeAlwaysThinkingRoute,
  normalizeRouteFragment,
  resolveDisplayedEffort,
  resolveEffortForModel,
  resolveGenerationReadyRoute,
  resolveUnderlyingRoute,
  type ResolvedUnderlyingRoute,
} from "@/lib/chat-session-route";
import {
  getPendingNewChatLlmSettings,
  getPendingNewChatLlmSettingsServerSnapshot,
  hydratePendingNewChatLlmSettings,
  setPendingNewChatLlmSettings,
  subscribePendingNewChatLlmSettings,
} from "@/lib/new-chat-llm-settings-store";
import {
  awaitSessionLlmSettingsReady,
  enqueueSessionLlmSettingsSave,
} from "@/lib/session-llm-settings-save-queue";
import {
  hasRouteBilling,
  parseBillingModelValue,
  routeBillingVariants,
} from "@/lib/model-role-billing";
import type { UserSettings } from "@/lib/user-settings";
import { isChatUsableModel } from "@/lib/model-purpose";

const STRICT_RUNTIME_PROVIDERS = new Set([
  "openai_compatible_local",
  "ollama",
  "sglang",
]);

function normalizedProviderId(value: unknown): string {
  return typeof value === "string" ? value.trim().toLowerCase() : "";
}

function isStrictRuntimeProvider(value: unknown): boolean {
  return STRICT_RUNTIME_PROVIDERS.has(normalizedProviderId(value));
}

/**
 * A new Chat may start before the defaults endpoint has produced its envelope.
 * A strict local route can still be authoritative when the runtime has both a
 * ready status and a served/catalog model proof. Keep this proof narrow so a
 * stale display-only runtime value cannot bypass the normal handoff guard.
 */
function getReadyRuntimeRouteProof(
  runtime: RuntimeContextValue,
): { provider: string; model: string } | null {
  if (runtime.llmStatus !== "ready") return null;
  const route = runtime.effectiveLlm ?? runtime.currentLlm;
  const provider = normalizedProviderId(route?.provider);
  const model = route?.model?.trim() ?? "";
  if (!provider || !model || !isStrictRuntimeProvider(provider)) return null;

  if (
    runtime.llmEngines.some(
      (engine) =>
        normalizedProviderId(engine.provider) === provider &&
        engine.model.trim() === model &&
        engine.available !== false &&
        engine.disabled !== true &&
        engine.unavailable !== true,
    )
  ) {
    return { provider, model };
  }

  const catalogProvider = runtime.llmCatalog?.providers?.find(
    (entry) => normalizedProviderId(entry.id) === provider,
  );
  if (!catalogProvider || catalogProvider.availability?.state === "error") {
    return null;
  }
  const advertisedModels = Array.isArray(catalogProvider.chat_models)
    ? catalogProvider.chat_models
    : catalogProvider.available_models;
  return advertisedModels?.some((entry) => entry.id === model)
    ? { provider, model }
    : null;
}

function uniqueModelOptions(
  options: readonly LlmCatalogModelOption[],
): LlmCatalogModelOption[] {
  const result: LlmCatalogModelOption[] = [];
  const seen = new Set<string>();
  for (const option of options) {
    const id = typeof option?.id === "string" ? option.id.trim() : "";
    if (!id || seen.has(id)) continue;
    seen.add(id);
    result.push(option);
  }
  return result;
}

/**
 * Resolve the model projection that is safe to expose in Chat settings.
 *
 * ``models`` is a settings/catalog projection.  For strict runtime providers
 * only ``chat_models`` (or the legacy ``available_models`` alias) proves that
 * a model is served or verified by the backend as locally auto-startable.
 * A missing projection can be recovered from
 * the engine endpoint's last-known-good candidates; an explicit empty
 * projection stays empty so stale models are never fabricated.
 */
function servedModelsForProvider(
  provider: LlmCatalogProvider | null | undefined,
  runtimeEngines: readonly RuntimeContextValue["llmEngines"][number][],
): LlmCatalogModelOption[] {
  const providerId = normalizedProviderId(provider?.id);
  const runtimeModels = runtimeEngines
    .filter((engine) => normalizedProviderId(engine.provider) === providerId)
    .filter((engine) => engine.available !== false && engine.disabled !== true && engine.unavailable !== true)
    .map((engine) => ({
      id: engine.model,
      label: engine.label || engine.model,
      reasoning_effort_options: engine.reasoning_effort_options,
      context_window_tokens: engine.context_window_tokens,
      supports_reasoning: engine.supports_reasoning,
    }));

  if (!provider) return uniqueModelOptions(runtimeModels);
  if (!isStrictRuntimeProvider(provider.id)) {
    return uniqueModelOptions(
      Array.isArray(provider.chat_models) ? provider.chat_models : provider.models ?? [],
    );
  }

  // A strict discovery error should retain last-known-good served candidates
  // when the backend preserved them (or when the engine endpoint supplied an
  // LKG).  It must not synthesize a model from the static settings catalog;
  // with no LKG, the selector remains empty and the retry path is explicit.
  if (provider.availability?.state === "error") {
    if (Array.isArray(provider.chat_models) && provider.chat_models.length > 0) {
      return uniqueModelOptions(provider.chat_models);
    }
    if (
      Array.isArray(provider.available_models) &&
      provider.available_models.length > 0
    ) {
      return uniqueModelOptions(provider.available_models);
    }
    return uniqueModelOptions(runtimeModels);
  }

  if (Array.isArray(provider.chat_models)) {
    // A non-empty discovery response is authoritative.  An explicit empty
    // response is also authoritative unless the backend marked it as an
    // error, in which case an engine LKG is safer than blanking controls.
    if (provider.chat_models.length > 0) {
      return uniqueModelOptions(provider.chat_models);
    }
    return [];
  }
  if (Array.isArray(provider.available_models)) {
    return uniqueModelOptions(provider.available_models);
  }
  return uniqueModelOptions(runtimeModels);
}

let displayedNewChatMainRoute: SessionMainRoute | null = null;
let generationReadyNewChatMainRoute: SessionMainRoute | null = null;
let newChatRouteSnapshotScopeKey: string | null = null;
let newChatRouteSnapshotOwner: symbol | null = null;

function toDisplayedMainRoute(
  route: ResolvedUnderlyingRoute,
  effort?: string,
): SessionMainRoute {
  const next: SessionMainRoute = {};
  if (route.provider) next.provider = route.provider;
  if (route.model) next.model = route.model;
  const trimmedEffort = effort?.trim();
  if (trimmedEffort) next.effort = trimmedEffort;
  if (route.billing === "paid") next.billing = "paid";
  return next;
}

function toGenerationMainRoute(route: ResolvedUnderlyingRoute): SessionMainRoute {
  const next: SessionMainRoute = {};
  if (route.provider) next.provider = route.provider;
  if (route.model) next.model = route.model;
  const trimmedEffort = route.effort.trim();
  if (trimmedEffort) next.effort = trimmedEffort;
  if (route.billing === "paid") next.billing = "paid";
  return next;
}

/** このタブの新規チャットが表示している解決済み route（選んだモデル、なければおまかせの先頭）。 */
export function getDisplayedNewChatMainRoute(scopeKey?: string): SessionMainRoute | null {
  if (scopeKey !== undefined && newChatRouteSnapshotScopeKey !== scopeKey) {
    return null;
  }
  return displayedNewChatMainRoute;
}

/**
 * 新規チャットの作成に渡す route: 利用者が新しい会話で選んだ 1 本だけ。
 * 選んでいなければ null（おまかせ: 経路を送らずに作り、窓口の Agent の経路で答える）。
 * 既定（effective_main）や runtime current の provisional 表示はここへ昇格させない。
 */
export function getGenerationReadyNewChatMainRoute(scopeKey?: string): SessionMainRoute | null {
  if (scopeKey !== undefined && newChatRouteSnapshotScopeKey !== scopeKey) {
    return null;
  }
  return generationReadyNewChatMainRoute;
}

export function resetDisplayedNewChatMainRoute(): void {
  displayedNewChatMainRoute = null;
  generationReadyNewChatMainRoute = null;
  newChatRouteSnapshotScopeKey = null;
  newChatRouteSnapshotOwner = null;
}

/**
 * 新規チャットの表示 route snapshot は commit 後の layout effect でのみ書く。
 * render 本体から module-global を触らないので、commit されなかった render が
 * 表示中 A を壊さない。layout effect は paint 前・click より先に走る。
 */
export function useSyncDisplayedNewChatMainRoute(
  sessionId: string | null | undefined,
  route: ResolvedUnderlyingRoute,
  effort?: string,
  generationReadyRoute: ResolvedUnderlyingRoute | null = route,
  scopeKey?: string,
): void {
  // Route objects are derived during render; primitive fields intentionally
  // form the dependency key so a fresh object does not re-run this snapshot
  // effect on every render.
  const routeProvider = route.provider;
  const routeModel = route.model;
  const routeBilling = route.billing;
  const generationProvider = generationReadyRoute?.provider ?? "";
  const generationModel = generationReadyRoute?.model ?? "";
  const generationEffort = generationReadyRoute?.effort ?? "";
  const generationBilling = generationReadyRoute?.billing;
  const snapshotScopeKey = scopeKey ?? "__legacy__";
  const [snapshotOwner] = useState(() => Symbol("new-chat-route-snapshot"));
  useLayoutEffect(() => {
    if (sessionId) {
      // Clear a committed new-chat snapshot as soon as this route scope moves
      // to a session. Without this fence, a late old draft snapshot can be
      // observed by another consumer during the session transition.
      if (
        newChatRouteSnapshotScopeKey !== null &&
        newChatRouteSnapshotScopeKey !== snapshotScopeKey &&
        newChatRouteSnapshotOwner === snapshotOwner
      ) {
        resetDisplayedNewChatMainRoute();
      }
      return;
    }
    displayedNewChatMainRoute = toDisplayedMainRoute(
      {
        provider: routeProvider,
        model: routeModel,
        effort: effort ?? "",
        billing: routeBilling,
      },
      effort,
    );
    generationReadyNewChatMainRoute = generationProvider && generationModel
      ? toGenerationMainRoute({
          provider: generationProvider,
          model: generationModel,
          effort: generationEffort,
          billing: generationBilling,
        })
      : null;
    newChatRouteSnapshotScopeKey = snapshotScopeKey;
    newChatRouteSnapshotOwner = snapshotOwner;
    return () => {
      if (
        newChatRouteSnapshotScopeKey === snapshotScopeKey &&
        newChatRouteSnapshotOwner === snapshotOwner
      ) {
        resetDisplayedNewChatMainRoute();
      }
    };
  }, [
    sessionId,
    routeProvider,
    routeModel,
    routeBilling,
    effort,
    generationProvider,
    generationModel,
    generationEffort,
    generationBilling,
    snapshotScopeKey,
    snapshotOwner,
  ]);
}

const defaultSessionSettings = (): SessionLlmSettings => ({
  main_route: {},
});

function cloneSettings(settings: SessionLlmSettings): SessionLlmSettings {
  return {
    main_route: settings.main_route ? { ...settings.main_route } : {},
    ...(settings.legacy ? { legacy: { ...settings.legacy } } : {}),
  };
}

type UseChatSessionRouteArgs = {
  sessionId?: string | null;
  runtime: RuntimeContextValue;
  userSettings?: UserSettings | null;
};

export function useChatSessionRoute({
  sessionId,
  runtime,
  userSettings,
}: UseChatSessionRouteArgs) {
  // User-scoped visibility is legacy state. Provider visibility is now read
  // from the DB-backed global catalog metadata below.
  void userSettings;
  const userId = useCurrentUserId();
  const routeScopeKey = `${userId ?? "__anonymous__"}\u0000${sessionId ?? "__new_chat__"}`;
  const [desiredSettings, setDesiredSettings] = useState<SessionLlmSettings>(
    defaultSessionSettings(),
  );
  const [sessionEffectiveMain, setSessionEffectiveMain] = useState<
    SessionLlmSettingsResponse["effective_main"] | null
  >(null);
  const [newChatEffectiveMain, setNewChatEffectiveMain] = useState<
    SessionLlmSettingsResponse["effective_main"] | null
  >(null);
  // おまかせ: the agent's route the server reports while the conversation (or new chat) has no model of its own.
  const [sessionAutoRoute, setSessionAutoRoute] = useState<AutoRoute | null>(null);
  const [newChatAutoRoute, setNewChatAutoRoute] = useState<AutoRoute | null>(null);
  const [routeLoading, setRouteLoading] = useState(false);
  // A failed read of the Chat's route (session settings / new-chat defaults) is shown, not hidden.
  const [routeLoadFailed, setRouteLoadFailed] = useState(false);
  const [routeReloadTick, setRouteReloadTick] = useState(0);
  const [resolvedRouteScopeKey, setResolvedRouteScopeKey] = useState<string | null>(null);
  const settingsRevisionRef = useRef(0);
  const desiredSettingsRef = useRef(desiredSettings);
  // New-chat pending settings are synchronous (memory/localStorage) and must be
  // considered before the async defaults request. In particular, do not let a
  // previous session's desiredSettings become the new-chat route for one render.
  // The pending store is external and observable: it re-renders this hook when
  // it hydrates from storage or when a selection is saved, so the hook does not
  // have to mirror it into its own state.
  const pendingStoreSettings = useSyncExternalStore(
    useCallback(
      (listener: () => void) => subscribePendingNewChatLlmSettings(listener, userId),
      [userId],
    ),
    () => getPendingNewChatLlmSettings(userId),
    getPendingNewChatLlmSettingsServerSnapshot,
  );
  const pendingSettings = sessionId
    ? defaultSessionSettings()
    : pendingStoreSettings;
  const routeSettings = sessionId
    ? resolvedRouteScopeKey === routeScopeKey
      ? desiredSettings
      : defaultSessionSettings()
    : pendingSettings;
  const scopedSessionEffectiveMain =
    sessionId && resolvedRouteScopeKey === routeScopeKey
      ? sessionEffectiveMain
      : null;
  const scopedNewChatEffectiveMain =
    !sessionId && resolvedRouteScopeKey === routeScopeKey
      ? newChatEffectiveMain
      : null;
  const scopedAutoRoute =
    resolvedRouteScopeKey === routeScopeKey
      ? sessionId
        ? sessionAutoRoute
        : newChatAutoRoute
      : null;

  // Event handlers read the latest settings through this ref.
  useLayoutEffect(() => {
    desiredSettingsRef.current = routeSettings;
  }, [routeSettings]);

  useEffect(() => {
    hydratePendingNewChatLlmSettings(userId);
  }, [userId]);

  useEffect(() => {
    let cancelled = false;

    const load = async () => {
      setRouteLoading(true);
      setRouteLoadFailed(false);
      const loadSettingsRevision = settingsRevisionRef.current;
      // An effective route is scoped to the current session/user. Clear the
      // previous response while the next one is in flight so it cannot become
      // generation authority during a session A/B or user switch.
      setSessionEffectiveMain(null);
      setNewChatEffectiveMain(null);
      setSessionAutoRoute(null);
      setNewChatAutoRoute(null);
      try {
        if (sessionId) {
          // A selector change persists asynchronously through the module-level
          // per-session PUT queue. If this hook is unmounted for another app
          // route and immediately mounted again, a GET must not overtake the
          // already-queued PUT and freeze this mount on stale server state.
          try {
            await awaitSessionLlmSettingsReady(sessionId);
          } catch {
            // Preference-save failure must not prevent loading the canonical
            // server state, matching the existing new-chat flush contract.
          }
          if (cancelled) return;

          const sessionEnvelope = await fetchSessionLlmSettings(sessionId);
          if (!cancelled) {
            // A selector PUT started after this GET must remain authoritative;
            // never hydrate a stale route over its pending selection fence.
            if (settingsRevisionRef.current !== loadSettingsRevision) {
              return;
            }
            setDesiredSettings(cloneSettings(sessionEnvelope.settings));
            setSessionEffectiveMain(sessionEnvelope.effective_main ?? null);
            setSessionAutoRoute(sessionEnvelope.auto_route ?? null);
            setNewChatEffectiveMain(null);
            setResolvedRouteScopeKey(routeScopeKey);
          }
        } else {
          const defaultsEnvelope = await fetchNewChatLlmDefaults();
          if (cancelled) return;
          // The read folds a failure into the empty envelope: say so instead of showing nothing.
          if (isEmptyNewChatLlmDefaults(defaultsEnvelope)) setRouteLoadFailed(true);

          const pending = getPendingNewChatLlmSettings(userId);
          setDesiredSettings(cloneSettings(pending));
          setSessionEffectiveMain(null);
          setNewChatEffectiveMain(defaultsEnvelope.effective_main ?? null);
          setNewChatAutoRoute(defaultsEnvelope.auto_route ?? null);
          setResolvedRouteScopeKey(routeScopeKey);
        }
      } catch {
        if (
          !cancelled &&
          settingsRevisionRef.current === loadSettingsRevision
        ) {
          setRouteLoadFailed(true);
          setDesiredSettings(
            sessionId
              ? defaultSessionSettings()
              : cloneSettings(getPendingNewChatLlmSettings(userId)),
          );
          setSessionEffectiveMain(null);
          setNewChatEffectiveMain(null);
          setResolvedRouteScopeKey(routeScopeKey);
        }
      } finally {
        if (!cancelled) setRouteLoading(false);
      }
    };

    void load();
    return () => {
      cancelled = true;
    };
  }, [routeScopeKey, sessionId, userId, routeReloadTick]);

  const runtimeRouteProof = !sessionId
    ? getReadyRuntimeRouteProof(runtime)
    : null;
  const routeContext = {
    sessionId,
    mainRoute: routeSettings.main_route,
    newChatEffectiveMain: scopedNewChatEffectiveMain,
    sessionEffectiveMain: scopedSessionEffectiveMain,
    runtimeProvider:
      runtimeRouteProof?.provider ?? runtime.currentLlm?.provider,
    runtimeModel: runtimeRouteProof?.model ?? runtime.currentLlm?.model,
    runtimeRouteReady: runtimeRouteProof !== null,
  };
  const displayedRoute = resolveUnderlyingRoute(routeContext);
  const rawGenerationReadyRoute = resolveGenerationReadyRoute(routeContext);
  const generationReadyRoute = normalizeAlwaysThinkingRoute(
    runtime.llmCatalog,
    rawGenerationReadyRoute,
  );
  const authoritativeRouteProvider = generationReadyRoute?.provider ?? "";
  const underlyingProvider = displayedRoute.provider;
  const underlyingModel = displayedRoute.model;

  const effectiveProvider = underlyingProvider;
  const effectiveModel = underlyingModel;

  const effectiveEffort = normalizeAlwaysThinkingRoute(
    runtime.llmCatalog,
    {
      ...displayedRoute,
      effort: resolveDisplayedEffort({
        ...routeContext,
      }),
    },
  )?.effort ?? "";

  const catalogProviders = useMemo(() => {
    const persistedProviders = runtime.llmCatalog?.providers ?? [];
    const chatStatusProviders = runtime.llmCatalog?.chat_providers ?? [];
    const chatStatusProviderIds = new Set(
      chatStatusProviders
        .filter((provider) => provider.chat_status?.selectable === false)
        .map((provider) => normalizedProviderId(provider.id))
        .filter((providerId): providerId is string => Boolean(providerId)),
    );
    const runtimeByProvider = new Map<
      string,
      RuntimeContextValue["llmEngines"]
    >();
    for (const engine of runtime.llmEngines) {
      const providerId = normalizedProviderId(engine.provider);
      if (!providerId || !engine.model?.trim()) continue;
      const current = runtimeByProvider.get(providerId) ?? [];
      current.push(engine);
      runtimeByProvider.set(providerId, current);
    }

    // The engine endpoint is the LLM last-known-good (LKG) source while the
    // richer catalog is still loading or recovering from an error.  Merge
    // only strict-runtime served candidates here; cloud providers retain the
    // catalog's broader settings list.
    const providers = persistedProviders.map((provider) => {
      if (!isStrictRuntimeProvider(provider.id)) return provider;
      const runtimeModels = runtimeByProvider.get(normalizedProviderId(provider.id)) ?? [];
      if (runtimeModels.length === 0) return provider;
      const existing = Array.isArray(provider.chat_models)
        ? provider.chat_models
        : Array.isArray(provider.available_models)
          ? provider.available_models
          : [];
      const runtimeOptions = runtimeModels.map((engine) => ({
        id: engine.model,
        label: engine.label || engine.model,
        reasoning_effort_options: engine.reasoning_effort_options,
        context_window_tokens: engine.context_window_tokens,
        supports_reasoning: engine.supports_reasoning,
      }));
      return {
        ...provider,
        // Preserve an explicit successful non-empty discovery response as the
        // authority.  Runtime engines fill only a missing/error projection;
        // this prevents stale strict models from being revived after an
        // explicit empty response.
        chat_models:
          existing.length > 0
            ? provider.chat_models ?? provider.available_models
            : !Array.isArray(provider.chat_models) &&
                provider.availability?.state !== "empty"
              ? uniqueModelOptions(runtimeOptions)
              : provider.chat_models,
      };
    });

    // If /llm/models is unavailable altogether, still expose the engine LKG
    // as a provider/model selector.  These entries are runtime candidates,
    // not fabricated static settings models.
    const knownProviders = new Set(
      providers.map((provider) => normalizedProviderId(provider.id)),
    );
    for (const [providerId, engines] of runtimeByProvider) {
      if (
        knownProviders.has(providerId) ||
        chatStatusProviderIds.has(providerId)
      ) {
        continue;
      }
      const first = engines[0];
      if (!first) continue;
      const options = engines
        .filter(
          (engine) =>
            engine.available !== false &&
            engine.disabled !== true &&
            engine.unavailable !== true,
        )
        .map((engine) => ({
          id: engine.model,
          label: engine.label || engine.model,
          reasoning_effort_options: engine.reasoning_effort_options,
          context_window_tokens: engine.context_window_tokens,
          supports_reasoning: engine.supports_reasoning,
        }));
      if (options.length === 0) continue;
      providers.push({
        id: first.provider,
        label: first.label || first.provider,
        models: [],
        chat_models: uniqueModelOptions(options),
      });
    }

    // The engine endpoint can legitimately succeed while the richer catalog
    // is still loading or has timed out. Preserve a non-strict effective
    // route as a selectable LKG candidate in that window. Strict runtimes
    // require an actually advertised engine (handled above), so a stale local
    // model is never fabricated from the route alone.
    const runtimeRoute = runtime.effectiveLlm ?? runtime.currentLlm;
    const runtimeProviderId = normalizedProviderId(runtimeRoute?.provider);
    const runtimeModelId = runtimeRoute?.model?.trim() ?? "";
    const runtimeHasProof =
      Boolean(runtimeProviderId && runtimeModelId) &&
      (!isStrictRuntimeProvider(runtimeProviderId) ||
        runtime.llmEngines.some(
          (engine) =>
            normalizedProviderId(engine.provider) === runtimeProviderId &&
            engine.model.trim() === runtimeModelId &&
            engine.available !== false &&
            engine.disabled !== true &&
            engine.unavailable !== true,
        ));
    if (
      runtimeHasProof &&
      runtimeRoute &&
      runtimeProviderId !== null &&
      !chatStatusProviderIds.has(runtimeProviderId)
    ) {
      const existingIndex = providers.findIndex(
        (provider) => normalizedProviderId(provider.id) === runtimeProviderId,
      );
      const existing = existingIndex >= 0 ? providers[existingIndex] : undefined;
      if (existing && !isStrictRuntimeProvider(runtimeProviderId)) {
        const existingModels = Array.isArray(existing.chat_models)
          ? existing.chat_models
          : existing.models;
        if (!existingModels.some((model) => model.id === runtimeModelId)) {
          providers[existingIndex] = {
            ...existing,
            chat_models: uniqueModelOptions([
              ...existingModels,
              { id: runtimeModelId, label: runtimeModelId },
            ]),
          };
        }
      } else if (!existing) {
        providers.push({
          id: runtimeRoute.provider,
          label: runtimeRoute.provider,
          models: [],
          chat_models: [{ id: runtimeModelId, label: runtimeModelId }],
        });
      }
    }

    // Keep a complete authoritative session/new-chat provider visible even
    // when a partial catalog omitted its entry.  The synthetic entry carries
    // no model list, so it cannot fabricate a stale model; the selected route
    // remains diagnostic until a served alternative is advertised.
    if (
      authoritativeRouteProvider &&
      !chatStatusProviderIds.has(
        normalizedProviderId(authoritativeRouteProvider) ?? "",
      ) &&
      !providers.some(
        (provider) =>
          normalizedProviderId(provider.id) ===
          normalizedProviderId(authoritativeRouteProvider),
      )
    ) {
      providers.push({
        id: authoritativeRouteProvider,
        label: authoritativeRouteProvider,
        models: [],
        chat_models: [],
      });
    }

    const available = filterAvailableProviders(
      providers,
      runtime.llmDeployment,
      (item) => item.id,
      (item) => item,
    );

    // Deployment availability describes the global runtime. A complete
    // session route is independently authoritative and may intentionally
    // differ from that runtime default. Preserve only that currently selected
    // provider so the controlled selector can represent the server state
    // without broadly bypassing deployment filtering.
    const authoritativeProvider = authoritativeRouteProvider
      ? providers.find(
          (item) =>
            normalizedProviderId(item.id) ===
            normalizedProviderId(authoritativeRouteProvider),
        ) ?? null
      : null;
    const authoritativeIsAvailable = Boolean(
      authoritativeProvider &&
        filterAvailableProviders(
          [authoritativeProvider],
          runtime.llmDeployment,
          (item) => item.id,
          (item) => item,
        ).length > 0,
    );
    const candidates =
      authoritativeProvider &&
      authoritativeIsAvailable &&
      !available.some(
        (item) =>
          normalizedProviderId(item.id) ===
          normalizedProviderId(authoritativeRouteProvider),
      )
        ? [authoritativeProvider, ...available]
        : available;

    const visibleCandidates = filterVisibleProviders(
      candidates,
      runtime.llmCatalog?.provider_visibility,
      [],
      (item) => item.id,
    ).filter(
      (item) =>
        normalizedProviderId(item.id) ===
          normalizedProviderId(authoritativeRouteProvider) ||
        (item.available !== false && item.disabled !== true),
    );
    const visibleChatStatuses = filterVisibleProviders(
      chatStatusProviders.filter(
        (provider) => provider.chat_status?.selectable === false,
      ),
      runtime.llmCatalog?.provider_visibility,
      [],
      (item) => item.id,
    );
    return [...visibleCandidates, ...visibleChatStatuses];
  }, [
    authoritativeRouteProvider,
    runtime.llmEngines,
    runtime.llmCatalog?.providers,
    runtime.llmCatalog?.chat_providers,
    runtime.llmCatalog?.provider_visibility,
    runtime.llmDeployment,
    runtime.currentLlm,
    runtime.effectiveLlm,
    sessionId,
    userId,
  ]);

  // A new chat is created with the model the user picked for it, or with no route (おまかせ). The server's
  // effective_main (the first of the agent's route) is shown, never sent.
  const pickedNewChatRoute = normalizeRouteFragment(routeSettings.main_route);
  const newChatCreateRoute =
    !sessionId && pickedNewChatRoute.provider && pickedNewChatRoute.model
      ? {
          provider: pickedNewChatRoute.provider,
          model: pickedNewChatRoute.model,
          effort: pickedNewChatRoute.effort ?? "",
          ...(pickedNewChatRoute.billing === "paid" ? { billing: "paid" as const } : {}),
        }
      : null;
  useSyncDisplayedNewChatMainRoute(
    sessionId,
    displayedRoute,
    effectiveEffort,
    newChatCreateRoute,
    routeScopeKey,
  );

  const effortOptions = useMemo(() => {
    const fromCatalog = getModelEffortOptionsFromCatalog(
      runtime.llmCatalog,
      effectiveProvider,
      effectiveModel,
    );
    const fromEngine = runtime.llmEngines.find(
      (engine) =>
        normalizedProviderId(engine.provider) ===
          normalizedProviderId(effectiveProvider) &&
        engine.model === effectiveModel,
    );
    const options =
      fromCatalog.length > 0
        ? fromCatalog
        : fromEngine?.reasoning_effort_options ?? [];
    const authoritativeEffort = sessionId ? effectiveEffort.trim() : "";
    return authoritativeEffort && !options.includes(authoritativeEffort)
      ? [authoritativeEffort, ...options]
      : options;
  }, [
    effectiveEffort,
    effectiveModel,
    effectiveProvider,
    runtime.llmCatalog,
    runtime.llmEngines,
    sessionId,
  ]);

  const selectedProvider =
    catalogProviders.find(
      (item) =>
        normalizedProviderId(item.id) === normalizedProviderId(effectiveProvider),
    ) ?? null;
  // 会話に使えないモデル（画像生成・音声・realtime 等）は選択肢に出さない。
  const providerModels = servedModelsForProvider(
    selectedProvider,
    runtime.llmEngines,
  ).filter(isChatUsableModel);
  // ``effectiveModel`` is intentionally not prepended when it disappeared
  // from the runtime projection.  The persisted/session route remains
  // untouched for execution compatibility, while the selector exposes only
  // models the runtime actually advertised.
  const modelOptions = providerModels;
  const modelDiscoveryError =
    selectedProvider?.availability?.state === "error"
      ? selectedProvider.availability.error?.trim() ||
        "現在のruntimeモデル一覧を取得できませんでした"
      : runtime.llmStatus === "stale" && runtime.llmCatalog == null
        ? "Model情報を一時取得できませんでした"
      : null;

  const hasSessionScopedRoute = sessionId
    ? hasExplicitSessionRoute(routeSettings.main_route) ||
      Boolean(scopedSessionEffectiveMain?.provider && scopedSessionEffectiveMain?.model)
    : hasExplicitSessionRoute(routeSettings.main_route);

  const persistDesiredSettings = useCallback(
    async (
      nextSettings: SessionLlmSettings,
      previousSettings?: SessionLlmSettings,
    ): Promise<SessionLlmSettingsResponse | null> => {
      const snapshot = cloneSettings(nextSettings);
      const revision = settingsRevisionRef.current + 1;
      settingsRevisionRef.current = revision;

      if (sessionId) {
          try {
          const saved = await enqueueSessionLlmSettingsSave(sessionId, () =>
            saveSessionLlmSettings(sessionId, snapshot),
          );
          if (settingsRevisionRef.current === revision) {
            setDesiredSettings(cloneSettings(saved.settings));
            setSessionEffectiveMain(saved.effective_main ?? null);
            setSessionAutoRoute(saved.auto_route ?? null);
            setResolvedRouteScopeKey(routeScopeKey);
          }
          return saved;
        } catch (error) {
          // The server refused the route and said why (e.g. 従量課金が許可されていない): show it as is.
          const reason = sessionSettingsRejectionMessage(error);
          if (!reason) throw error;
          toast.error(reason);
          if (previousSettings && settingsRevisionRef.current === revision) {
            // Show what the server still has. The queue keeps the refusal as its last error and would block
            // the next send, so saving the kept route clears it.
            setDesiredSettings(cloneSettings(previousSettings));
            void enqueueSessionLlmSettingsSave(sessionId, () =>
              saveSessionLlmSettings(sessionId, cloneSettings(previousSettings)),
            ).catch(() => undefined);
          }
          return null;
        }
      }

      if (!userId) return null;
      setPendingNewChatLlmSettings(snapshot, userId);
      if (settingsRevisionRef.current === revision) {
        setDesiredSettings(snapshot);
      }
      return null;
    },
    [routeScopeKey, sessionId, userId],
  );

  const applyDesiredSettings = useCallback(
    (updater: (current: SessionLlmSettings) => SessionLlmSettings) => {
      const previous = cloneSettings(desiredSettingsRef.current);
      const next = cloneSettings(updater(cloneSettings(previous)));
      setDesiredSettings(next);
      void persistDesiredSettings(next, previous);
      return next;
    },
    [persistDesiredSettings],
  );

  const updateProvider = useCallback(
    (nextProvider: string) => {
      const provider = catalogProviders.find(
        (item) =>
          normalizedProviderId(item.id) === normalizedProviderId(nextProvider),
      );
      if (provider?.chat_status?.selectable === false) return;
      const availableModels = servedModelsForProvider(
        provider,
        runtime.llmEngines,
      );
      // A new provider starts on the free route, so OpenAI / OpenRouter prefer a model that has one.
      const hasFreeRoute = (modelId: string) =>
        !hasRouteBilling(nextProvider) ||
        routeBillingVariants(nextProvider, modelId).includes("free");
      const firstModel =
        availableModels.find((item) => hasFreeRoute(item.id))?.id ??
        availableModels[0]?.id ??
        "";
      const configuredModel = provider?.configured_model?.trim();
      const nextModel =
        configuredModel &&
        hasFreeRoute(configuredModel) &&
        availableModels.some((item) => item.id === configuredModel)
          ? configuredModel
          : firstModel;
      if (!nextProvider) return;
      if (!nextModel) {
        toast.error(
          normalizedProviderId(nextProvider) === "openai_compatible_local"
            ? "利用可能なローカルモデルがありません。設定のモデル画面でGGUFの保存先とllama.cppの設定を確認してください。"
            : provider?.availability?.error || "利用可能なモデルがありません。モデル一覧を更新してください。",
        );
        return;
      }

      const buildNextSettings = (current: SessionLlmSettings): SessionLlmSettings => {
        const previousEffort = current.main_route?.effort;
        const nextEffort = resolveEffortForModel(
          runtime.llmCatalog,
          nextProvider,
          nextModel,
          previousEffort,
        );
        const mainRoute: NonNullable<SessionLlmSettings["main_route"]> = {
          provider: nextProvider,
          model: nextModel,
        };
        if (nextEffort) {
          mainRoute.effort = nextEffort;
        }
        return { main_route: mainRoute };
      };

      applyDesiredSettings((current) => buildNextSettings(current));
    },
    [
      applyDesiredSettings,
      catalogProviders,
        desiredSettingsRef,
      persistDesiredSettings,
      runtime.llmCatalog,
      runtime.llmEngines,
      sessionId,
      userId,
    ],
  );

  const updateModel = useCallback(
    (nextValue: string) => {
      // The Model select's value is `<model>` or, for the 従量課金 route, `<model>#paid`.
      const { model: nextModel, billing: nextBilling } =
        parseBillingModelValue(nextValue);
      applyDesiredSettings((current) => {
        const { provider } = resolveUnderlyingRoute({
          sessionId,
          mainRoute: current.main_route,
          newChatEffectiveMain: scopedNewChatEffectiveMain,
          sessionEffectiveMain: scopedSessionEffectiveMain,
          runtimeProvider: runtime.currentLlm?.provider,
          runtimeModel: runtime.currentLlm?.model,
        });
        if (!provider || !nextModel) return current;

        const providerEntry = catalogProviders.find(
          (item) =>
            normalizedProviderId(item.id) === normalizedProviderId(provider),
        );
        const availableModels = servedModelsForProvider(
          providerEntry,
          runtime.llmEngines,
        );
        if (!providerEntry || !availableModels.some((item) => item.id === nextModel)) {
          return current;
        }

        const nextEffort = resolveEffortForModel(
          runtime.llmCatalog,
          provider,
          nextModel,
          current.main_route?.effort,
        );
        const mainRoute: NonNullable<SessionLlmSettings["main_route"]> = {
          provider,
          model: nextModel,
        };
        if (nextEffort) {
          mainRoute.effort = nextEffort;
        }
        // Changing the model starts from the free route; only an explicit paid choice marks it.
        if (nextBilling === "paid" && hasRouteBilling(provider)) {
          mainRoute.billing = "paid";
        }
        return { main_route: mainRoute };
      });
    },
    [
      applyDesiredSettings,
      scopedNewChatEffectiveMain,
      runtime.currentLlm?.model,
      runtime.currentLlm?.provider,
      runtime.llmCatalog,
      runtime.llmEngines,
      catalogProviders,
      scopedSessionEffectiveMain,
      sessionId,
    ],
  );

  const updateEffort = useCallback(
    (nextEffort: string) => {
      const normalizedEffort = nextEffort.trim();
      if (!normalizedEffort) return;

      applyDesiredSettings((current) => {
        const { provider, model, billing } = resolveUnderlyingRoute({
          sessionId,
          mainRoute: current.main_route,
          newChatEffectiveMain: scopedNewChatEffectiveMain,
          sessionEffectiveMain: scopedSessionEffectiveMain,
          runtimeProvider: runtime.currentLlm?.provider,
          runtimeModel: runtime.currentLlm?.model,
        });
        if (!provider || !model) return current;

        // The effort belongs to the same route: keep its free / paid kind.
        return {
          main_route: {
            provider,
            model,
            effort: normalizedEffort,
            ...(billing === "paid" ? { billing } : {}),
          },
        };
      });
    },
    [
      applyDesiredSettings,
      scopedNewChatEffectiveMain,
      runtime.currentLlm?.model,
      runtime.currentLlm?.provider,
      scopedSessionEffectiveMain,
      sessionId,
    ],
  );

  /** The chat-usable models one provider serves (the same list the Model field shows for the selected provider). */
  const modelOptionsForProvider = useCallback(
    (providerId: string): LlmCatalogModelOption[] => {
      const providerEntry = catalogProviders.find(
        (item) => normalizedProviderId(item.id) === normalizedProviderId(providerId),
      );
      if (!providerEntry) return [];
      return servedModelsForProvider(providerEntry, runtime.llmEngines).filter(isChatUsableModel);
    },
    [catalogProviders, runtime.llmEngines],
  );

  /**
   * Picks provider, model and (optionally) effort in one save, as the model picker does: the provider is not
   * saved on its own first. `value` is `<model>` or, for the 従量課金 route, `<model>#paid`. A provider that is
   * not selectable or a model it does not serve is ignored, as in `updateModel`. Returns whether it was applied.
   */
  const selectRoute = useCallback(
    (nextProvider: string, nextValue: string, nextEffort?: string): boolean => {
      const { model: nextModel, billing: nextBilling } = parseBillingModelValue(nextValue);
      const providerEntry = catalogProviders.find(
        (item) => normalizedProviderId(item.id) === normalizedProviderId(nextProvider),
      );
      if (!providerEntry || providerEntry.chat_status?.selectable === false || !nextModel) return false;
      if (!servedModelsForProvider(providerEntry, runtime.llmEngines).some((item) => item.id === nextModel)) return false;
      applyDesiredSettings((current) => {
        const effort = resolveEffortForModel(
          runtime.llmCatalog,
          providerEntry.id,
          nextModel,
          // おまかせ中は会話自身の effort が無いので、表示中の effort を引き継ぐ。
          nextEffort?.trim() || current.main_route?.effort || effectiveEffort,
        );
        const mainRoute: NonNullable<SessionLlmSettings["main_route"]> = { provider: providerEntry.id, model: nextModel };
        if (effort) mainRoute.effort = effort;
        if (nextBilling === "paid" && hasRouteBilling(providerEntry.id)) mainRoute.billing = "paid";
        return { main_route: mainRoute };
      });
      return true;
    },
    [applyDesiredSettings, catalogProviders, effectiveEffort, runtime.llmCatalog, runtime.llmEngines],
  );

  /**
   * Back to おまかせ: the conversation drops its own model (`main_route: {}` is saved; the server then answers
   * with the agent's route), and a new chat's pick is cleared.
   */
  const resetToAuto = useCallback(() => {
    applyDesiredSettings(() => ({ main_route: {} }));
  }, [applyDesiredSettings]);

  const flushPendingSave = useCallback(async () => {
    if (!sessionId) return;
    await awaitSessionLlmSettingsReady(sessionId);
  }, [sessionId]);

  const settingsLoading = routeLoading;
  // おまかせ: no model of its own. Shown once the route is read (an unread or failed read is not おまかせ).
  const isAutoRoute =
    !hasExplicitSessionRoute(routeSettings.main_route) &&
    resolvedRouteScopeKey === routeScopeKey &&
    Boolean(
      scopedAutoRoute ||
        (sessionId
          ? scopedSessionEffectiveMain?.provider && scopedSessionEffectiveMain?.model
          : scopedNewChatEffectiveMain?.provider && scopedNewChatEffectiveMain?.model),
    );
  const summaryLabel = underlyingProvider && underlyingModel
    ? formatRouteLabelWithBilling(displayedRoute, catalogProviders)
    : "";

  return {
    catalogProviders,
    effectiveProvider,
    effectiveModel,
    effectiveEffort,
    effectiveBilling: displayedRoute.billing,
    effortOptions,
    modelOptions,
    modelDiscoveryError,
    hasSessionScopedRoute,
    sessionEffectiveMain: scopedSessionEffectiveMain,
    newChatEffectiveMain: scopedNewChatEffectiveMain,
    /** The agent's route while the conversation has no model of its own; null without an agent route. */
    autoRoute: scopedAutoRoute,
    isAutoRoute,
    resetToAuto,
    generationReadyRoute,
    isLoading: settingsLoading,
    routeLoading: settingsLoading,
    routeLoadFailed,
    reloadRoute: () => setRouteReloadTick((value) => value + 1),
    settingsLoading,
    providerDisabled: settingsLoading,
    // A provider can remain selected while its current model is stale or the
    // catalog is temporarily unavailable.  Keep the model control interactive
    // whenever at least one served/LKG alternative is advertised; an explicit
    // empty/error projection with no alternatives is the only empty lockout.
    modelDisabled: settingsLoading || !effectiveProvider || modelOptions.length === 0,
    effortDisabled: settingsLoading || effortOptions.length === 0,
    summaryLabel,
    // A new Chat's desired settings are the pending store itself.
    desiredSettings: sessionId ? desiredSettings : pendingSettings,
    sessionSettings: sessionId ? desiredSettings : null,
    pendingSettings,
    updateProvider,
    updateModel,
    updateEffort,
    modelOptionsForProvider,
    selectRoute,
    flushPendingSave,
    persistSettings: persistDesiredSettings,
  };
}
