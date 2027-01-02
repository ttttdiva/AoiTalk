"use client";

import { CHAT_COMPOSER_COLUMN, CHAT_COMPOSER_FRAME } from "./chat-surface";
import {
  useState,
  useRef,
  useEffect,
  useLayoutEffect,
  useCallback,
  useMemo,
  useSyncExternalStore,
  type Dispatch,
  type ReactNode,
  type SetStateAction,
} from "react";
import { useSWRConfig } from "swr";
import {
  Brain,
  Send,
  Square,
  Plus,
  Paperclip,
  X,
  FolderOpen,
  Search,
  CornerDownRight,
  Pencil,
  Gauge,
  AppWindow,
} from "lucide-react";
import { MentionMenu, type MentionItem } from "@/components/chat/mention-menu";
import { ChatIntentDialog } from "@/components/chat/chat-intent-dialog";
import { useChatIntent } from "@/hooks/use-chat-intent";
import { appendChatIntent, type ChatIntentCandidate } from "@/lib/chat-intent-api";
import { ChatComposerInput } from "@/components/chat/chat-composer-input";
import { useAgentChatModelRoute } from "@/components/chat/use-agent-chat-model-route";
import {
  isComposerShortcutOwner,
  registerComposerScope,
} from "@/lib/composer-shortcut-owner";
import { ChatQuickPrompts } from "@/components/chat/chat-quick-prompts";
import {
  AppContextPicker,
  type ChatAppContextSelection,
} from "@/components/chat/app-context-picker";
import { GenerationProfileSelector } from "@/components/chat/generation-profile-selector";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuCheckboxItem,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import {
  Command,
  CommandInput,
  CommandList,
  CommandEmpty,
  CommandGroup,
  CommandItem,
} from "@/components/ui/command";
import { cn, formatBytes } from "@/lib/utils";
import { resolveChatToolsRequired } from "@/lib/chat-tool-intent";
import { useMarkdownShortcuts } from "@/hooks/use-markdown-shortcuts";
import { useSnippetAutocomplete } from "@/hooks/use-snippet-autocomplete";
import { SnippetPopup } from "@/components/ui/snippet-popup";
import { VoicePanel } from "@/components/voice/voice-panel";
import { useSnippets } from "@/contexts/snippets-context";
import { useUserSettings } from "@/contexts/user-settings-context";
import type { UserSettings } from "@/lib/user-settings";
import type { JobQuestionReply } from "@/lib/job-question-reply";
import { useCurrentUserId } from "@/components/providers/swr-global-provider";
import {
  getChatComposerShortcutAction,
  resolveComposerBusyEnterAction,
} from "@/lib/chat-keyboard-shortcuts";
import { ComposerAttachmentPreview } from "./composer-attachment-preview";
import { chatAttachmentError } from "@/lib/chat-attachment-validation";
import type { LlmMode } from "@/lib/chat-api";
import {
  DEFAULT_GENERATION_PROFILE,
  GENERATION_PROFILE_STORAGE_KEY,
  getSettingsGenerationProfile,
  loadStoredGenerationProfile,
  normalizeGenerationProfile,
  saveStoredGenerationProfile,
  type GenerationProfile,
} from "@/lib/generation-profile";
import {
  DEFAULT_PLANNING_POLICY,
  loadStoredPlanningPolicy,
  normalizePlanningPolicy,
  PLANNING_POLICY_STORAGE_KEY,
  saveStoredPlanningPolicy,
  type PlanningPolicy,
} from "@/lib/planning-policy";
import { PlanningPolicySelector } from "@/components/chat/planning-policy-selector";
import { safeLocalStorage, safeSessionStorage } from "@/lib/safe-storage";
import {
  parseChatDraftHandoff,
  peekChatDraftHandoffRaw,
  takeChatDraftHandoff,
} from "@/lib/chat-draft-handoff";
import {
  EMPTY_CHAT_COMPOSER_DRAFT,
  NEW_CHAT_COMPOSER_DRAFT_KEY,
  type ChatComposerDispatchMode,
  type ChatComposerDraft,
  clearChatComposerDraft,
  flushChatComposerDraftStore,
  getChatComposerDraft,
  gcChatComposerDrafts,
  hydrateChatComposerDraft,
  promoteNewChatComposerDraft,
  subscribeChatComposerDraft,
  updateChatComposerDraft,
} from "@/lib/chat-composer-draft-store";
import { isChatComposerCursorInCodeBlock } from "@/lib/chat-composer-blocks";
import { formatRouteDisplayLabel } from "@/lib/chat-session-route";
import { autoRouteRowSub, autoRouteTitle } from "@/lib/chat-auto-route";
import { billingPermissionHref } from "@/components/settings/agent-map/agent-map-links";
import { routeBillingSuffix } from "@/lib/model-role-billing";
import { useChatSessionRoute } from "@/hooks/use-chat-session-route";
import { useLocalRuntimeStatus } from "@/hooks/use-local-runtime-status";
import {
  completeChatCommandPrefix,
  filterChatCommands,
  filterVisibleChatSkillCommands,
  firstMatchingChatCommand,
  findChatCommand,
  isHiddenChatSkillName,
  isChatHelpCommand,
  isSlashCommandToken,
  resolveChatCommandSubmission,
  type ActiveChatCommand,
  type ChatCommandDefinition,
  type ChatCommandCapability,
} from "@/lib/chat-commands";
import {
  CHAT_SEND_RESTORE_EVENT,
  type ChatSendAttachmentMetadata,
  type ChatSendRestoreEventDetail,
} from "@/lib/chat-send-outbox";
import { toast } from "sonner";
import { createDocsNodeWikilink } from "@/lib/docs-references";
import {
  resolveEffectiveModelId,
  resolveEffectiveProviderId,
} from "@/lib/llm-provider-visibility";
import {
  ChatModelPicker,
  type ChatPickerPeople,
} from "@/components/chat/chat-model-picker";
import { providerLabel as catalogProviderLabel } from "@/lib/provider-labels";
import { displayModelOptionLabel } from "@/lib/local-runtime-status";
import { characterOptionLabel } from "@/lib/character-options";
import { effortLabel, isNamedEffort } from "@/lib/effort-labels";
import {
  useOptionalRuntimeContext,
  type RuntimeContextValue,
  type RuntimeLlmEngine,
} from "@/contexts/runtime-context";

export type ChatComposerProps = {
  onSend: (
    content: string,
    files?: File[],
    mentions?: MentionItem[],
    generationProfile?: GenerationProfile,
    commandCapabilities?: ChatCommandCapability[],
    toolsRequired?: boolean,
    appContext?: ChatAppContextSelection | null,
    options?: ChatComposerSendOptions,
  ) => void | boolean | ChatComposerSendResult | Promise<void | boolean | ChatComposerSendResult>;
  onSteer?: (content: string) => void;
  onStop?: () => void;
  disabled: boolean;
  busy?: boolean;
  /** A dedicated controller may keep the composer visible while blocking a
   * second root-lane submission instead of queueing/steering it. */
  /** "queue" (default): personal — hold the send in the generation queue.
   * "send": shared — send immediately even while generation is active.
   * "block": reject a second submission while generation is active. */
  busySubmitBehavior?: "queue" | "block" | "send";
  /** generation reducerが初回terminal遷移時だけ更新する一意キー */
  generationTerminalKey?: string | null;
  attachedFiles: File[];
  onAttachedFilesChange: (next: SetStateAction<File[]>, sessionKey?: string) => void;
  onAttachmentsPromoted?: (sessionId: string, submittedFiles: File[]) => void;
  projectContextEnabled?: boolean;
  onProjectContextToggle?: (enabled: boolean) => void;
  deepResearchEnabled?: boolean;
  onDeepResearchToggle?: (enabled: boolean) => void;
  llmMode?: LlmMode;
  llmModeOptions?: LlmMode[];
  llmModeLabels?: Record<string, string>;
  llmModeLoading?: boolean;
  llmModeError?: string | null;
  onLlmModeChange?: (mode: LlmMode) => void;
  projectId?: string | null;
  /**
   * プロジェクト選択の初期復元が完了したか。false の間はスキル一覧の取得を待つ。
   * 未指定時は true 扱い（従来どおり即時取得）。
   */
  projectScopeReady?: boolean;
  sessionId?: string | null;
  /** Durable Operations Agent binding for this Chat session, when present. */
  agentId?: string | null;
  /** Shortcut ownership priority when several composers are mounted (AoiDots passes 2). */
  composerShortcutPriority?: number;
  appContext?: ChatAppContextSelection | null;
  onAppContextChange?: (value: ChatAppContextSelection | null) => void;
  /** S9 supplies a session for Live Voice when this composer is a new chat. */
  ensureLiveVoiceConversationSession?: () => Promise<string>;
  /** Latest durable assistant answer used by Local Pipeline TTS. */
  voiceAssistantMessage?: { id: string; text: string } | null;
  /** Durable draft namespace for a non-route-owned controller. */
  draftKey?: string | null;
};

export type ChatComposerSendResult =
  | "accepted"
  | "pending"
  | "failed"
  /** The bubble/outbox retained the submission for an inline retry. */
  | "retained";

export type ChatComposerSendOptions = {
  freeModelsOnly?: boolean;
  /** Called only for this send's new session, immediately before activation. */
  onSessionPromoted?: (sessionId: string) => void;
  /** Reuse a durable idempotency key when restoring a failed send. */
  clientMessageId?: string;
  /** True only when this composer explicitly changed the generation profile. */
  generationProfileChangedByUser?: boolean;
  /** Replay the route selected when an uncertain draft was first submitted. */
  dispatchMode?: ChatComposerDispatchMode;
  /** Set by the chat page in "この質問に回答" mode: the Job question this send answers. */
  jobQuestionReply?: JobQuestionReply;
};

const intentAttachmentIds = new WeakMap<File, number>();
const UUID_CLIENT_MESSAGE_ID = /^[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/iu;
let nextIntentAttachmentId = 0;
function getIntentAttachmentId(file: File): number {
  let id = intentAttachmentIds.get(file);
  if (id === undefined) {
    id = ++nextIntentAttachmentId;
    intentAttachmentIds.set(file, id);
  }
  return id;
}

const STRICT_RUNTIME_PROVIDERS = new Set([
  "openai_compatible_local",
  "ollama",
  "sglang",
]);

type DisplayRoute = {
  provider: string;
  model: string;
};

/**
 * Runtime LLM metadata is loaded from more than one endpoint.  The engine
 * response (or a catalog response) can therefore be available before
 * `currentLlm` has been committed.  Keep that partial information useful for
 * the small, non-authoritative Provider / Model summary without changing the
 * route used for generation.
 */
function normalizeDisplayRoute(
  provider?: string | null,
  model?: string | null,
): DisplayRoute | null {
  const normalizedProvider = provider?.trim().toLowerCase() ?? "";
  const normalizedModel = model?.trim() ?? "";
  return normalizedProvider && normalizedModel
    ? { provider: normalizedProvider, model: normalizedModel }
    : null;
}

function resolveRuntimeDisplayRoute(
  runtime: RuntimeContextValue,
): DisplayRoute | null {
  const current = normalizeDisplayRoute(
    runtime.currentLlm?.provider,
    runtime.currentLlm?.model,
  );
  if (current) return current;

  const effective = normalizeDisplayRoute(
    runtime.effectiveLlm?.provider,
    runtime.effectiveLlm?.model,
  );
  if (effective) return effective;

  const persisted = normalizeDisplayRoute(
    runtime.persistedLlm?.provider,
    runtime.persistedLlm?.model,
  );
  if (persisted) return persisted;

  const catalogCurrent = normalizeDisplayRoute(
    runtime.llmCatalog?.current?.provider,
    runtime.llmCatalog?.current?.model,
  );
  if (catalogCurrent) return catalogCurrent;

  // This is intentionally provisional: the session/new-chat route remains
  // authoritative when it becomes available.  It only prevents an unrelated
  // catalog/character/features request from blanking an engine-first display.
  const firstEngine = runtime.llmEngines.find((engine) =>
    normalizeDisplayRoute(engine.provider, engine.model),
  );
  return firstEngine
    ? normalizeDisplayRoute(firstEngine.provider, firstEngine.model)
    : null;
}

function draftsMatch(a: ChatComposerDraft, b: ChatComposerDraft): boolean {
  const activeCommandMatches =
    a.activeCommand === b.activeCommand ||
    (a.activeCommand !== null &&
      b.activeCommand !== null &&
      a.activeCommand.command === b.activeCommand.command &&
      a.activeCommand.label === b.activeCommand.label &&
      a.activeCommand.description === b.activeCommand.description &&
      a.activeCommand.kind === b.activeCommand.kind &&
      a.activeCommand.capability === b.activeCommand.capability);
  return (
    a.content === b.content &&
    a.clientMessageId === b.clientMessageId &&
    a.dispatchMode === b.dispatchMode &&
    a.toolFreeMode === b.toolFreeMode &&
    activeCommandMatches &&
    a.mentions.length === b.mentions.length &&
    a.mentions.every(
      (mention, index) =>
        mention.type === b.mentions[index]?.type &&
        mention.id === b.mentions[index]?.id &&
        mention.name === b.mentions[index]?.name &&
        mention.detail === b.mentions[index]?.detail,
    )
  );
}

function createComposerClientMessageId(): string {
  if (typeof crypto !== "undefined" && "randomUUID" in crypto) {
    return crypto.randomUUID();
  }
  return `00000000-0000-4000-8000-${Math.random().toString(16).slice(2, 14).padEnd(12, "0")}`;
}

export type SubmittedSteeringInstruction = {
  id: string;
  content: string;
  createdAt: string;
  status: "sending" | "interrupting" | "queued" | "failed";
};

type QueuedChatMessage = {
  id: string;
  sessionId: string | null;
  content: string;
  // 添付は composer state から切り離して送信単位で保持する。
  // File は localStorage に保存できないため、キューが生きている間だけ
  // メモリ上の snapshot として扱い、draft storage には含めない。
  attachedFiles: File[];
  generationProfile: GenerationProfile;
  generationProfileChangedByUser: boolean;
  mentions: MentionItem[];
  capabilities: ChatCommandCapability[];
  toolsRequired?: boolean;
  appContext: ChatAppContextSelection | null;
  draftSnapshot: ChatComposerDraft;
  // enqueue 中も下書きを localStorage に保持するための専用スコープ。
  draftStorageKey: string;
  // session 切替後も失敗したキューを元の会話へ復元する。
  draftRestoreKey: string;
};

// crypto.randomUUID は secure context 限定のため、LAN の http 配信などでも
// 落ちないようフォールバックを用意する。
function createQueueId(): string {
  if (
    typeof crypto !== "undefined" &&
    typeof crypto.randomUUID === "function"
  ) {
    return crypto.randomUUID();
  }
  return `queue-${Date.now()}-${Math.random().toString(36).slice(2)}`;
}

/**
 * Re-attach files from a failed/edited queue item without duplicating files
 * that are already present in the current composer.  File object identity is
 * intentional: two files with the same name are still distinct attachments.
 */
function appendQueuedAttachments(
  current: File[],
  queued: readonly File[],
): File[] {
  if (queued.length === 0) return current;
  const available = new Map<File, number>();
  for (const file of current) {
    available.set(file, (available.get(file) ?? 0) + 1);
  }
  const additions: File[] = [];
  for (const file of queued) {
    const count = available.get(file) ?? 0;
    if (count > 0) {
      available.set(file, count - 1);
    } else {
      additions.push(file);
    }
  }
  return additions.length > 0 ? [...current, ...additions] : current;
}

/** Remove only the files belonging to one queue item, preserving newer input. */
function removeQueuedAttachments(
  current: File[],
  queued: readonly File[],
): File[] {
  if (queued.length === 0 || current.length === 0) return current;
  const remaining = new Map<File, number>();
  for (const file of queued) {
    remaining.set(file, (remaining.get(file) ?? 0) + 1);
  }
  let removed = false;
  const next = current.filter((file) => {
    const count = remaining.get(file) ?? 0;
    if (count <= 0) return true;
    remaining.set(file, count - 1);
    removed = true;
    return false;
  });
  return removed ? next : current;
}

// Browser-only values (localStorage / sessionStorage / "has the client
// hydrated") are read through useSyncExternalStore.  The server snapshot is
// what SSR and the first hydration pass render, so they stay identical; the
// real value is picked up right after hydration without an effect + setState.
// Storage writes are not observable in-tab, but every render re-reads the
// snapshot, which is all these preferences need.
const subscribeToBrowserOnlyValue = () => () => {};
const getHydratedSnapshot = () => true;
const getServerHydratedSnapshot = () => false;
const getServerStorageSnapshot = (): string | null => null;

const COMPOSER_CHIP_CLASSNAME =
  "@container/chip min-w-[9rem] max-w-[16rem] flex-[0_1_13rem]";

/** Character and model settings share one picker; existing explicit Agent
 * bindings retain their route without exposing an Agent selection control. */
function ModelControl({
  runtime,
  userSettings,
  llmMode,
  llmModeOptions,
  llmModeLabels,
  llmModeLoading = false,
  llmModeError = null,
  onLlmModeChange,
  sessionId,
  userScopeKey,
  modelPickerOpen,
  onModelPickerOpenChange,
  finalFocus,
  onLlmModeRefresh,
  agentId,
}: {
  runtime: RuntimeContextValue;
  userSettings: UserSettings | null | undefined;
  llmMode?: LlmMode;
  llmModeOptions: LlmMode[];
  llmModeLabels: Record<string, string>;
  llmModeLoading?: boolean;
  llmModeError?: string | null;
  onLlmModeChange?: (mode: LlmMode) => void;
  sessionId?: string | null;
  userScopeKey?: string | null;
  /** Controlled open state for the unified picker, e.g. toggled by Ctrl+Shift+M. */
  modelPickerOpen?: boolean;
  onModelPickerOpenChange?: (open: boolean) => void;
  finalFocus?: () => HTMLElement | null;
  onLlmModeRefresh?: () => Promise<void>;
  agentId?: string | null;
}) {
  const normalizedAgentId = agentId?.trim() || null;
  const agentBound = Boolean(normalizedAgentId);
  const routeState = useChatSessionRoute({
    runtime,
    sessionId,
    userSettings,
  });
  const {
    effectiveProvider: sessionProvider,
    effectiveModel: sessionModel,
    effectiveEffort,
    effortOptions: sessionEffortOptions,
    effortDisabled: routeEffortDisabled,
    hasSessionScopedRoute,
    settingsLoading: routeSettingsLoading,
    newChatEffectiveMain,
    modelDiscoveryError,
    summaryLabel,
    updateEffort,
    modelOptionsForProvider,
    selectRoute,
    ...routeFields
  } = routeState;
  const [modeRefreshing] = useState(false);
  const [internalPickerOpen, setInternalPickerOpen] = useState(false);
  const pickerOpen = modelPickerOpen ?? internalPickerOpen;
  const setPickerOpen = useCallback(
    (next: boolean) => {
      if (onModelPickerOpenChange) onModelPickerOpenChange(next);
      else setInternalPickerOpen(next);
    },
    [onModelPickerOpenChange],
  );

  const llmStatus =
    runtime.llmStatus ??
    (runtime.llmEngines.length > 0 || runtime.currentLlm
      ? "ready"
      : runtime.isConnected
        ? "loading"
        : "error");
  const runtimeDisplayRoute = resolveRuntimeDisplayRoute(runtime);
  const llmDataPending = llmStatus === "loading" || runtime.llmRefreshing === true;
  const currentEngine: RuntimeLlmEngine | null = runtimeDisplayRoute
    ? {
        provider: runtimeDisplayRoute.provider,
        model: runtimeDisplayRoute.model,
        label: runtimeDisplayRoute.model,
      }
    : null;
  const deploymentProvider = resolveEffectiveProviderId(runtime.llmDeployment);
  const deploymentModel = resolveEffectiveModelId(runtime.llmDeployment);
  const effectiveLabel = formatRouteDisplayLabel(deploymentProvider ?? "", deploymentModel ?? "", routeFields.catalogProviders);
  // The "effective" labels and the Provider / Model fields must come from the
  // same route state.  `generationReadyRoute` resolves a complete explicit
  // selection first (exactly what the Model field shows and the next turn
  // uses) and only then the server's `effective_main`, which catches up one
  // save/defaults round-trip after a change.  Preferring `effective_main`
  // here made the label show the previous model for a moment after the user
  // picked another one.
  //
  // A session's effective route is authoritative for that conversation.  The
  // deployment metadata is the runtime default/constraint, not the route that
  // will be used for a session with an explicit effective route.  Keep these
  // labels separate so a Qwen session is not reported as the global Gemma
  // default in Chat settings.
  const authoritativeMainRoute = routeFields.generationReadyRoute;
  const authoritativeMainLabel = authoritativeMainRoute
    ? formatRouteDisplayLabel(
        authoritativeMainRoute.provider,
        authoritativeMainRoute.model,
        routeFields.catalogProviders,
      )
    : "";
  // 「（無料枠）」「（従量課金）」 is added where the label is shown.
  const sessionEffectiveLabel = sessionId ? authoritativeMainLabel : "";
  const hasSessionEffectiveRoute = Boolean(
    sessionId && hasSessionScopedRoute && sessionEffectiveLabel,
  );
  const newChatEffectiveLabel =
    !sessionId &&
    (hasSessionScopedRoute ||
      (newChatEffectiveMain?.provider && newChatEffectiveMain?.model))
      ? authoritativeMainLabel
      : "";
  const fixedDeployment =
    runtime.llmDeployment?.fixed === true &&
    Boolean(deploymentProvider && deploymentModel);
  const selectedRouteProvider = fixedDeployment
    ? deploymentProvider || ""
    : sessionProvider || runtimeDisplayRoute?.provider || "";
  const selectedRouteModel = fixedDeployment
    ? deploymentModel || ""
    : sessionModel || runtimeDisplayRoute?.model || "";
  const hasUsableLlmSnapshot = Boolean(
    runtime.llmEngines.length > 0 ||
      runtime.currentLlm ||
      runtime.llmCatalog?.providers?.some((provider) => {
        const models = Array.isArray(provider.chat_models)
          ? provider.chat_models
          : provider.models ?? [];
        return models.length > 0;
      }) ||
      (sessionProvider && sessionModel) ||
      (deploymentProvider && deploymentModel),
  );
  // Health is a connectivity hint, not a reason to strand controls when a
  // usable catalog/engine/session snapshot is already on screen.
  const healthUnavailable = !runtime.isConnected && !hasUsableLlmSnapshot;
  const modelBusy = runtime.llmChanging || modeRefreshing || healthUnavailable;
  const selectedEngine = [
    ...runtime.llmEngines,
    ...(currentEngine ? [currentEngine] : []),
  ].find(
    (engine) =>
      engine.provider.trim().toLowerCase() === selectedRouteProvider.trim().toLowerCase() &&
      engine.model === selectedRouteModel,
  );
  const selectedCatalogProvider = routeFields.catalogProviders?.find(
    (provider) =>
      provider.id.trim().toLowerCase() === selectedRouteProvider.trim().toLowerCase(),
  );
  const selectedCatalogModels = Array.isArray(selectedCatalogProvider?.chat_models)
    ? selectedCatalogProvider?.chat_models ?? []
    : selectedCatalogProvider &&
        !STRICT_RUNTIME_PROVIDERS.has(selectedCatalogProvider.id.trim().toLowerCase())
      ? selectedCatalogProvider.models ?? []
      : [];
  const selectedCatalogModel = selectedCatalogModels.find(
    (model) => model.id === selectedRouteModel,
  );
  const localRuntimeStatus = useLocalRuntimeStatus({
    provider: selectedRouteProvider,
    model: selectedRouteModel,
    runtime: selectedCatalogModel?.runtime,
    enabled: selectedRouteProvider.trim().toLowerCase() === "openai_compatible_local",
  });
  const localRuntimeReadiness = localRuntimeStatus.readiness;
  const effortUnsupported =
    selectedEngine?.supports_reasoning === false ||
    selectedCatalogModel?.supports_reasoning === false;
  const modeDataPending = llmModeLoading || modeRefreshing;
  const modeDataError = Boolean(llmModeError);
  const catalogEffortOptions = effortUnsupported
    ? []
    : sessionEffortOptions.length
      ? sessionEffortOptions
      : selectedEngine?.reasoning_effort_options ?? [];
  const effectiveOptions = effortUnsupported
    ? []
    : catalogEffortOptions.length
      ? catalogEffortOptions
      : llmModeOptions.length
        ? llmModeOptions
        : llmMode
          ? [llmMode]
          : [];
  const effectiveMode = effortUnsupported
    ? ""
    : effectiveEffort && effectiveOptions.includes(effectiveEffort)
      ? effectiveEffort
      : llmMode && effectiveOptions.includes(llmMode)
        ? llmMode
        : (effectiveOptions[0] ?? "");
  const displayScopeKey = `${userScopeKey ?? ""}:${sessionId ?? "__new_chat__"}`;
  const displayRouteLabel =
    summaryLabel ||
    (sessionProvider && sessionModel
      ? `${formatRouteDisplayLabel(sessionProvider, sessionModel, routeFields.catalogProviders)}${routeBillingSuffix({
          provider: sessionProvider,
          model: sessionModel,
          billing: routeFields.effectiveBilling,
        })}`
      : "") ||
    (runtimeDisplayRoute
      ? formatRouteDisplayLabel(runtimeDisplayRoute.provider, runtimeDisplayRoute.model, routeFields.catalogProviders)
      : "");
  // `llmRefreshing` covers catalog/character/features refreshes as well as
  // the engine endpoint.  It must not turn a known route back into a loading
  // placeholder.  Track whether this composer has ever had a display route so
  // the loading copy is reserved for the genuinely empty first load.
  const [lastKnownDisplayRoute, setLastKnownDisplayRoute] = useState<{
    scopeKey: string;
    label: string;
  } | null>(() =>
    displayRouteLabel
      ? { scopeKey: displayScopeKey, label: displayRouteLabel }
      : null,
  );
  // While a session/user route request is in flight, summaryLabel may still
  // be the previous scope's value for one render.  Do not promote that
  // transient value into the new scope's last-known display snapshot.
  if (
    displayRouteLabel &&
    !routeSettingsLoading &&
    (lastKnownDisplayRoute?.scopeKey !== displayScopeKey ||
      lastKnownDisplayRoute.label !== displayRouteLabel)
  ) {
    setLastKnownDisplayRoute({
      scopeKey: displayScopeKey,
      label: displayRouteLabel,
    });
  }
  const lastKnownDisplayRouteLabelForScope =
    lastKnownDisplayRoute?.scopeKey === displayScopeKey
      ? lastKnownDisplayRoute.label
      : "";
  const lastKnownDisplayRouteLabel =
    !displayRouteLabel &&
    (llmStatus === "loading" || runtime.llmRefreshing === true)
      ? lastKnownDisplayRouteLabelForScope
      : "";
  const resolvedDisplayRouteLabel =
    displayRouteLabel || lastKnownDisplayRouteLabel;
  const showInitialModelLoading =
    !resolvedDisplayRouteLabel &&
    !lastKnownDisplayRouteLabelForScope &&
    llmStatus === "loading";
  const effortDisabled =
    routeEffortDisabled ||
    healthUnavailable ||
    fixedDeployment ||
    modeRefreshing ||
    (!hasSessionScopedRoute && !onLlmModeChange);
  const characterStatus =
    runtime.characterStatus ??
    (runtime.characters.length > 0
      ? "ready"
      : runtime.llmRefreshing || runtime.llmStatus === "loading"
        ? "loading"
        : runtime.llmStatus === "error"
          ? "error"
          : "ready");
  const characterMetadataLoading =
    runtime.characters.length === 0 &&
    (characterStatus === "loading" || runtime.characterRefreshing === true);
  const characterMetadataError = characterStatus === "error";
  const characterMetadataStale = characterStatus === "stale";
  // Keep the picker mounted while character metadata is in flight/failed so
  // users receive an explicit status and retry action instead of a silently
  // disappearing control.  A plain empty/ready snapshot remains hidden for
  // backwards compatibility with runtimes that do not expose characters.
  const characterControlVisible =
    runtime.characters.length > 0 ||
    characterMetadataLoading ||
    characterMetadataError ||
    (characterMetadataStale && runtime.characters.length === 0) ||
    characterMetadataStale;
  const characterOptions = runtime.characters.length > 0
    ? runtime.characters
    : runtime.currentCharacter
      ? [{ slug: runtime.currentCharacter, name: runtime.currentCharacter }]
      : [];
  const characterDisabled =
    characterMetadataLoading ||
    characterMetadataError ||
    runtime.characterChanging === true ||
    (!runtime.isConnected &&
      !(
        (runtime.characterStatus === "ready" ||
          runtime.characterStatus === "stale") &&
        runtime.characters.length > 0
      ));
  const currentCharacter = runtime.characters.find(
    (character) => character.slug === runtime.currentCharacter,
  );
  const characterLabel = currentCharacter
    ? characterOptionLabel(currentCharacter, runtime.characters)
    : runtime.currentCharacter || "—";
  const retryCharacters = runtime.refreshCharacters ?? runtime.refreshLlm;

  // Provider names as the picker shows them: an entry made up from a route only carries its id as the label, so the
  // known provider name is used there (the comparisons above keep the plain labels).
  const namedCatalogProviders = routeFields.catalogProviders.filter(
    (item) => item.label?.trim() && item.label.trim() !== item.id,
  );
  const selectedProviderLabel = selectedRouteProvider
    ? catalogProviderLabel(selectedRouteProvider, namedCatalogProviders)
    : "";
  const selectedModelOption = selectedRouteProvider
    ? modelOptionsForProvider(selectedRouteProvider).find((item) => item.id === selectedRouteModel)
    : undefined;
  const selectedModelName = selectedRouteModel
    ? selectedModelOption
      ? displayModelOptionLabel(selectedModelOption)
      : selectedCatalogModel?.label?.trim() || selectedRouteModel
    : "";
  // A model whose catalog lists no strengths cannot take one; the fallback modes are not offered then.
  const pickerEffortUnsupported =
    effortUnsupported ||
    (catalogEffortOptions.length === 0 && effortDisabled && !llmDataPending && Boolean(selectedRouteModel));
  const chipEffort =
    !pickerEffortUnsupported && effectiveMode ? formatLlmModeLabel(effectiveMode, llmModeLabels) : null;
  const chipName = fixedDeployment
    ? selectedModelName || effectiveLabel || "固定のモデル"
    : selectedModelName ||
      // While metadata refreshes the route can be briefly unknown: keep the last label shown for this scope.
      resolvedDisplayRouteLabel ||
      (showInitialModelLoading ? "モデルを読み込み中…" : llmStatus === "error" ? "モデルを読み込めません" : "");
  const chipPaid = routeFields.effectiveBilling === "paid";
  // おまかせ: the conversation (or the new chat) has no model of its own; the agent's route answers, and the chip
  // shows its first model.
  const autoChip = routeState.isAutoRoute && !fixedDeployment;
  const autoRouteHover = autoChip && routeState.autoRoute
    ? autoRouteTitle(routeState.autoRoute, routeFields.catalogProviders)
    : null;
  const baseChipTitle = [
    selectedProviderLabel && selectedModelName
      ? `${selectedProviderLabel} · ${selectedModelName}${chipPaid ? "（従量課金）" : routeBillingSuffix({ provider: selectedRouteProvider, model: selectedRouteModel })}`
      : chipName || "モデル未選択",
    chipEffort ? `effort ${chipEffort}` : null,
    fixedDeployment ? "この環境ではモデルが固定されています" : null,
  ]
    .filter(Boolean)
    .join(" · ");
  const chipTitle = autoChip
    ? [`おまかせ · ${baseChipTitle}`, autoRouteHover].filter(Boolean).join(" ／ ")
    : baseChipTitle;
  const pickerStatus: "ready" | "loading" | "error" =
    routeFields.catalogProviders.length > 0
      ? "ready"
      : llmDataPending
        ? "loading"
        : llmStatus === "error" || llmStatus === "stale" || runtime.llmCatalog == null
          ? "error"
          : "ready";
  const pickerScopeNote: ReactNode =
    routeState.routeLoadFailed && !hasSessionEffectiveRoute && !newChatEffectiveLabel ? (
      <span role="alert" data-chat-route-load-failed="true" className="text-destructive">
        {sessionId ? "この会話の設定" : "新しい会話の設定"}を読み込めませんでした。{" "}
        <button type="button" className="font-medium text-primary underline-offset-2 hover:underline" onClick={() => routeState.reloadRoute()}>
          再読み込み
        </button>
      </span>
    ) : sessionId ? (
      // A pick is saved to this conversation only (a new conversation starts on おまかせ).
      "この会話に使います"
    ) : (
      "この新しい会話に使います"
    );
  const retryModels = runtime.refreshLlm ? () => void runtime.refreshLlm?.() : undefined;

  const applyMode = useCallback(
    (nextMode: LlmMode) => {
      if (!nextMode || nextMode === effectiveMode) return;
      const shouldPersistEffortToRoute = sessionId
        ? hasSessionScopedRoute
        : Boolean(sessionProvider && sessionModel);
      if (shouldPersistEffortToRoute) {
        void updateEffort(nextMode);
        return;
      }
      onLlmModeChange?.(nextMode);
    },
    [
      effectiveMode,
      hasSessionScopedRoute,
      onLlmModeChange,
      sessionId,
      sessionModel,
      sessionProvider,
      updateEffort,
    ],
  );

  const peopleCharacter: ChatPickerPeople["character"] | undefined =
    characterControlVisible
      ? {
          options: characterOptions.map((character) => {
            const label = characterOptionLabel(character, characterOptions);
            const slug = character.slug.trim();
            const sub = slug && slug.toLowerCase() !== character.name.trim().toLowerCase() ? slug : undefined;
            const avatarUrl = "avatarUrl" in character ? character.avatarUrl : undefined;
            return {
              id: character.slug,
              label,
              ...(sub ? { sub } : {}),
              ...(avatarUrl ? { avatarUrl } : {}),
            };
          }),
          value: runtime.currentCharacter ?? "",
          status: characterMetadataLoading
            ? "loading"
            : characterMetadataError
              ? "error"
              : characterMetadataStale
                ? "stale"
                : "ready",
          columnDisabledReason:
            characterDisabled && !characterMetadataLoading && !characterMetadataError
              ? "キャラクターを変更できません"
              : undefined,
          onRetry: retryCharacters ? () => void retryCharacters() : undefined,
          onPick: (slug: string) => {
            void runtime.changeCharacter(slug, sessionId);
          },
        }
      : undefined;
  const people: ChatPickerPeople = {
    ...(peopleCharacter ? { character: peopleCharacter } : {}),
  };
  const chipWho = {
    characterName:
      characterControlVisible && runtime.currentCharacter ? characterLabel : null,
    characterAvatarUrl:
      characterControlVisible && runtime.currentCharacter
        ? currentCharacter?.avatarUrl ?? null
        : null,
  };
  const whoTitle = [
    characterControlVisible && runtime.currentCharacter
      ? `キャラクター: ${characterLabel}`
      : null,
  ]
    .filter(Boolean)
    .join(" ・ ");
  const fullChipTitle = [whoTitle, chipTitle].filter(Boolean).join(" ・ ");
  if (agentBound && normalizedAgentId) {
    return (
      <AgentBoundModelPicker
        key={normalizedAgentId}
        agentId={normalizedAgentId}
        people={people}
        chipWho={chipWho}
        scopeKey={userScopeKey ?? null}
        open={pickerOpen}
        onOpenChange={setPickerOpen}
        finalFocus={finalFocus}
      />
    );
  }

  return (
    <ChatModelPicker
      scopeKey={userScopeKey ?? null}
      providers={routeFields.catalogProviders}
      modelsFor={modelOptionsForProvider}
      selection={
        selectedRouteProvider && selectedRouteModel
          ? { provider: selectedRouteProvider, model: selectedRouteModel, billing: routeFields.effectiveBilling ?? null }
          : null
      }
      onSelect={(provider, value) => (modelBusy || routeSettingsLoading ? false : selectRoute(provider, value))}
      effort={{
        options: effectiveOptions.map((mode) => ({ value: mode, label: formatLlmModeLabel(mode, llmModeLabels), description: getLlmModeDescription(mode) })),
        value: effectiveMode,
        unsupported: pickerEffortUnsupported,
        disabled: effortDisabled,
        pending: llmDataPending || modeDataPending,
        onChange: (mode) => applyMode(mode as LlmMode),
      }}
      status={pickerStatus}
      stale={Boolean(modelDiscoveryError) || (llmStatus === "stale" && routeFields.catalogProviders.length > 0)}
      onRetry={modeDataError && onLlmModeRefresh ? () => void onLlmModeRefresh() : retryModels}
      scopeNote={pickerScopeNote}
      statusSlot={
        <div className="space-y-2 px-1 pt-2 text-xs">
          {runtime.llmChangeError ? (
            <p role="alert" className="text-destructive">{runtime.llmChangeError}</p>
          ) : null}
          {!fixedDeployment &&
            runtime.llmCatalog != null &&
            !llmDataPending &&
            !modelDiscoveryError &&
            selectedRouteProvider &&
            selectedRouteModel &&
            !selectedCatalogModel ? (
            <p role="alert" className="text-amber-700 dark:text-amber-300">
              いまのモデルは使えなくなっています。別のモデルを選んでください。
            </p>
          ) : null}
          {localRuntimeReadiness ? (
            <div
              role={localRuntimeStatus.error ? "alert" : "status"}
              aria-live="polite"
              data-testid="chat-local-runtime-readiness"
              className={cn(
                "rounded-md border px-2 py-1.5",
                localRuntimeReadiness.state === "ready"
                  ? "border-emerald-500/40 text-emerald-800 dark:text-emerald-200"
                  : localRuntimeReadiness.state === "failed" || localRuntimeStatus.error
                    ? "border-destructive/40 text-destructive"
                    : "border-border-subtle text-muted-foreground",
              )}
            >
              <span className="block font-medium">ローカルモデル: {localRuntimeReadiness.label}</span>
              {localRuntimeReadiness.detail ? <span className="block break-words opacity-80">{localRuntimeReadiness.detail}</span> : null}
              <button
                type="button"
                className="mt-1 text-primary underline-offset-2 hover:underline"
                onClick={() => void localRuntimeStatus.refresh()}
                disabled={localRuntimeStatus.loading}
              >
                再取得
              </button>
            </div>
          ) : null}
        </div>
      }
      chip={{
        // おまかせは提供元の印の場所の ✦ で示し、名前の欄はモデル名に使う（1280 幅で切れないように）。
        name: chipName,
        effort: chipEffort,
        paid: chipPaid,
        providerId: selectedRouteProvider,
        providerLabel: selectedProviderLabel,
        title: fullChipTitle,
        auto: autoChip,
        who: chipWho.characterName ? chipWho : undefined,
      }}
      auto={
        fixedDeployment
          ? undefined
          : {
              active: autoChip,
              label: "おまかせ",
              sub: autoRouteRowSub(routeState.autoRoute, autoChip) ?? undefined,
              title: autoRouteHover ?? undefined,
              onPick: routeState.resetToAuto,
            }
      }
      fixed={fixedDeployment}
      people={people}
      modelRegion={
        fixedDeployment
            ? { kind: "fixed", summary: `固定のモデル: ${effectiveLabel}` }
            : pickerStatus !== "ready"
              ? {
                  kind: "status",
                  message: pickerStatus === "loading"
                    ? "モデルの一覧を読み込んでいます…"
                    : "モデルの一覧を読み込めませんでした。少し待ってから読み込み直してください。",
                  tone: pickerStatus === "loading" ? "loading" : "error",
                  onRetry: retryModels,
                }
              : undefined
      }
      chipClassName={COMPOSER_CHIP_CLASSNAME}
      selectBlocked={modelBusy || routeSettingsLoading}
      open={pickerOpen}
      onOpenChange={setPickerOpen}
      finalFocus={finalFocus}
    />
  );
}

/**
 * The model side of the unified picker for an Agent-bound conversation:
 * the Agent's own route, saved the moment a model or an effort is picked
 * (useAgentChatModelRoute).
 */
function AgentBoundModelPicker({
  agentId,
  people,
  chipWho,
  scopeKey,
  open,
  onOpenChange,
  finalFocus,
  panelError,
}: {
  agentId: string;
  people: ChatPickerPeople;
  chipWho: { characterName: string | null; characterAvatarUrl?: string | null };
  scopeKey: string | null;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  finalFocus?: () => HTMLElement | null;
  panelError?: { message: string; onRetry?: () => void } | null;
}) {
  const openRef = useRef(open);
  useEffect(() => {
    openRef.current = open;
  }, [open ]);
  const route = useAgentChatModelRoute(agentId, openRef);
  const selectedModel = route.selection
    ? route.modelsFor(route.selection.provider).find((model) => model.id === route.selection?.model)
    : undefined;
  const providerName = route.selection
    ? catalogProviderLabel(
        route.selection.provider,
        route.providers.filter((item) => item.label?.trim() && item.label.trim() !== item.id),
      )
    : "";
  const modelName =
    selectedModel?.label?.trim() || route.selection?.model || "";
  const effortText =
    !route.effort.unsupported && route.effort.value
      ? effortLabel(route.effort.value)
      : null;
  return (
    <ChatModelPicker
      scopeKey={scopeKey}
      providers={route.providers}
      modelsFor={route.modelsFor}
      selection={route.selection}
      onSelect={route.onSelect}
      effort={route.effort}
      status="ready"
      stale={false}
      // 保存中は行の選択（「指定を外す」を含む）を止め、保存されずに閉じるのを防ぐ。
      selectBlocked={route.saving}
      onRetry={route.reload}
      scopeNote={route.scopeNote}
      chip={{
        name:
          modelName ||
          route.poolLabel ||
          (route.status === "loading" ? "モデルを読み込み中…" : "モデル未選択"),
        effort: effortText,
        paid: route.selection?.billing === "paid",
        providerId: route.selection?.provider ?? "",
        providerLabel: providerName,
        title: [
          chipWho.characterName ? `キャラクター: ${chipWho.characterName}` : null,
          providerName && modelName ? `${providerName} · ${modelName}` : modelName || route.poolLabel || "モデル未選択",
          effortText ? `effort ${effortText}` : null,
        ]
          .filter(Boolean)
          .join(" ・ "),
        who: chipWho.characterName ? chipWho : undefined,
      }}
      auto={route.clearSpec}
      people={people}
      modelRegion={route.modelRegion}
      poolLabel={route.poolLabel}
      chipClassName={COMPOSER_CHIP_CLASSNAME}
      panelError={route.status === "ready" && route.error
        ? {
            message: route.error,
            onRetry: route.retry,
            ...(route.error.includes("従量課金が許可されていません") && (route.errorProvider ?? route.selection?.provider)
              ? { actionHref: billingPermissionHref((route.errorProvider ?? route.selection?.provider)!), actionLabel: "許可する →" }
              : {}),
          }
        : panelError ?? null}
      open={open}
      onOpenChange={onOpenChange}
      finalFocus={finalFocus}
    />
  );
}

/** Keep the connection status accessible even without a runtime. */
function RuntimeLessModelPicker({
  open,
  onOpenChange,
  finalFocus,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  finalFocus?: () => HTMLElement | null;
}) {
  return (
    <ChatModelPicker
      scopeKey={null}
      providers={[]}
      modelsFor={() => []}
      selection={null}
      onSelect={() => false}
      effort={{
        options: [],
        value: "",
        unsupported: false,
        disabled: true,
        pending: true,
        onChange: () => {},
      }}
      status="loading"
      stale={false}
      scopeNote="接続を待っています"
      chip={{
        name: "モデル: 接続待ち",
        effort: null,
        paid: false,
        providerId: "",
        providerLabel: "",
        title: "モデル: 接続待ち",
      }}
      modelRegion={{
        kind: "status",
        message: "モデルの情報を読み込めません（接続を待っています）",
        tone: "loading",
      }}
      chipClassName={COMPOSER_CHIP_CLASSNAME}
      open={open}
      onOpenChange={onOpenChange}
      finalFocus={finalFocus}
    />
  );
}

type SkillSlashCommand = {
  command: string;
  description: string;
  usage: string;
};

type SlashMenuItem =
  | {
      kind: "chat";
      command: ChatCommandDefinition;
    }
  | {
      kind: "skill";
      command: SkillSlashCommand;
    };

type SkillApiItem = {
  name: string;
  description?: string;
  trigger_mode?: string;
};

async function fetchSkillSlashCommands(
  projectId?: string | null,
): Promise<SkillSlashCommand[]> {
  const searchParams = new URLSearchParams();
  if (projectId) searchParams.set("project_id", projectId);
  const query = searchParams.toString();
  const res = await fetch(
    `/api/python-proxy/skills${query ? `?${query}` : ""}`,
    {
      credentials: "include",
    },
  );
  if (!res.ok) throw new Error(`API Error: ${res.status}`);
  const data: { skills?: SkillApiItem[] } = await res.json();
  return filterVisibleChatSkillCommands(
    (data.skills ?? [])
      // AUTO は LLM 自動判断専用なのでスラッシュ候補から除外する
      .filter((skill) => skill.trigger_mode !== "auto")
      .filter((skill) => !isHiddenChatSkillName(skill.name))
      .map((skill) => {
        // Keep existing display/casing for ordinary skills while stripping a
        // defensive leading slash from legacy API rows.
        const skillName = String(skill.name ?? "")
          .trim()
          .replace(/^\/+/, "");
        return {
          command: `/${skillName}`,
          description: skill.description || "スキル",
          usage: `/${skillName} [入力]`,
        };
      }),
  );
}

const LLM_MODE_DESCRIPTIONS: Record<string, string> = {
  fast: "軽い推論ですばやく返します。",
  thinking: "難しい依頼向けに、より深く考えます。",
  always: "常に考えます（このモデルには考えないモードがありません）。",
  none: "追加の推論をしません。",
  minimal: "推論を最小限にします。",
  low: "effort は低めです。",
  medium: "effort は標準です。",
  high: "effort は高めです。",
  xhigh: "effort は最高です。",
  max: "effort は最大です。",
};

function formatLlmModeLabel(
  mode: LlmMode,
  labels: Record<string, string>,
): string {
  if (!mode) return "不明";
  // The shared name first (low / medium / xhigh …, the same on every screen); the server's label only for a mode
  // the table does not name.
  if (isNamedEffort(mode)) return effortLabel(mode);
  return labels[mode]?.trim() || mode;
}

function getLlmModeDescription(mode: LlmMode): string {
  return LLM_MODE_DESCRIPTIONS[mode] ?? "この応答モードを使います。";
}

type FreeChatModel = {
  rank: number;
  label: string;
  provider: string;
  model: string;
  eligible: boolean;
  reason: string | null;
  remaining_ratio: number | null;
};

function freeModelUnavailableLabel(reason: string | null): string {
  if (reason === "quota_exhausted") return "枯渇";
  if (reason === "disabled") return "無効";
  if (reason === "model_not_free") return "無料対象外";
  return "利用不可";
}

export function ChatComposer({
  onSend: onSendProp,
  onSteer,
  onStop,
  disabled,
  busy = false,
  busySubmitBehavior = "queue",
  generationTerminalKey = null,
  attachedFiles,
  onAttachedFilesChange,
  onAttachmentsPromoted,
  projectContextEnabled = false,
  onProjectContextToggle,
  deepResearchEnabled = false,
  onDeepResearchToggle,
  llmMode,
  llmModeOptions = [],
  llmModeLabels = {},
  llmModeLoading = false,
  llmModeError = null,
  onLlmModeChange,
  projectId,
  projectScopeReady = true,
  sessionId,
  agentId,
  composerShortcutPriority = 1,
  appContext = null,
  onAppContextChange,
  ensureLiveVoiceConversationSession,
  voiceAssistantMessage = null,
  draftKey,
}: ChatComposerProps) {
  const runtime = useOptionalRuntimeContext();
  const composerRootRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const root = composerRootRef.current;
    if (!root) return;
    return registerComposerScope(root, composerShortcutPriority);
  }, [composerShortcutPriority]);
  const { mutate: mutateSWR } = useSWRConfig();
  const refreshLlmMode = useCallback(async () => {
    await mutateSWR("chat/llm-mode");
  }, [mutateSWR]);
  // AppLayout の getSession() で確定した ID を使い、認証状態の再取得待ちで
  // 新規チャット下書きが別スコープへ移る競合を避ける。
  const draftUserId = useCurrentUserId();
  const onSend = onSendProp;
  const composerDraftKey =
    draftKey ?? sessionId ?? NEW_CHAT_COMPOSER_DRAFT_KEY;
  const composerDraft = useSyncExternalStore(
    (listener) =>
      subscribeChatComposerDraft(composerDraftKey, listener, draftUserId),
    () => getChatComposerDraft(composerDraftKey, draftUserId),
    () => EMPTY_CHAT_COMPOSER_DRAFT,
  );
  const updateComposerDraft = useCallback(
    (
      updater: (
        current: typeof EMPTY_CHAT_COMPOSER_DRAFT,
      ) => typeof EMPTY_CHAT_COMPOSER_DRAFT,
    ) => updateChatComposerDraft(composerDraftKey, updater, draftUserId),
    [composerDraftKey, draftUserId],
  );
  const setValue = useCallback<Dispatch<SetStateAction<string>>>(
    (next) =>
      updateComposerDraft((current) => {
        const content = typeof next === "function" ? next(current.content) : next;
        return {
          ...current,
          content,
          ...(content !== current.content
            ? { clientMessageId: undefined, dispatchMode: undefined }
            : {}),
        };
      }),
    [updateComposerDraft],
  );
  const setMentions = useCallback<Dispatch<SetStateAction<MentionItem[]>>>(
    (next) =>
      updateComposerDraft((current) => {
        const mentions = typeof next === "function" ? next(current.mentions) : next;
        const changed =
          mentions.length !== current.mentions.length ||
          mentions.some((mention, index) => {
            const previous = current.mentions[index];
            return (
              mention.type !== previous?.type ||
              mention.id !== previous?.id ||
              mention.name !== previous?.name ||
              mention.detail !== previous?.detail
            );
          });
        return {
          ...current,
          mentions,
          ...(changed
            ? { clientMessageId: undefined, dispatchMode: undefined }
            : {}),
        };
      }),
    [updateComposerDraft],
  );
  const setActiveCommand = useCallback<
    Dispatch<SetStateAction<ActiveChatCommand | null>>
  >(
    (next) =>
      updateComposerDraft((current) => {
        const activeCommand =
          typeof next === "function" ? next(current.activeCommand) : next;
        const changed = activeCommand?.command !== current.activeCommand?.command;
        return {
          ...current,
          activeCommand,
          ...(changed
            ? { clientMessageId: undefined, dispatchMode: undefined }
            : {}),
        };
      }),
    [updateComposerDraft],
  );
  // This is a routing mode, not part of the message draft. Keep it selected
  // when a send clears the draft, including New Chat -> session promotion.
  const freeModeKey = "__chat_free_models_only__";
  const toolFreeMode = useSyncExternalStore(
    (listener) => subscribeChatComposerDraft(freeModeKey, listener, draftUserId),
    () => getChatComposerDraft(freeModeKey, draftUserId).toolFreeMode,
    () => false,
  );
  const setToolFreeMode = useCallback<Dispatch<SetStateAction<boolean>>>(
    (next) => {
      updateChatComposerDraft(freeModeKey, (current) => ({
        ...current,
        toolFreeMode: typeof next === "function" ? next(current.toolFreeMode) : next,
      }), draftUserId);
      updateComposerDraft((current) => ({
        ...current, clientMessageId: undefined, dispatchMode: undefined,
      }));
    },
    [draftUserId, updateComposerDraft],
  );
  const setDeepResearchMode = useCallback(
    (enabled: boolean) => {
      const dispatchMode: ChatComposerDispatchMode = enabled
        ? "deep_research"
        : "chat";
      updateComposerDraft((current) => {
        const currentMode = current.dispatchMode ??
          (deepResearchEnabled ? "deep_research" : "chat");
        return {
          ...current,
          dispatchMode,
          ...(currentMode !== dispatchMode
            ? { clientMessageId: undefined }
            : {}),
        };
      });
      onDeepResearchToggle?.(enabled);
    },
    [deepResearchEnabled, onDeepResearchToggle, updateComposerDraft],
  );
  const prepareComposerDispatch = useCallback(
    (
      submittedDraft: ChatComposerDraft | undefined,
      commandCapabilities?: ChatCommandCapability[],
    ): {
      draft: ChatComposerDraft | undefined;
      dispatchMode: ChatComposerDispatchMode;
    } => {
      const dispatchMode = commandCapabilities?.length
        ? "chat"
        : submittedDraft?.dispatchMode ??
          (submittedDraft?.clientMessageId
            ? "chat"
            : deepResearchEnabled
              ? "deep_research"
              : "chat");
      if (!submittedDraft || dispatchMode !== "deep_research") {
        return { draft: submittedDraft, dispatchMode };
      }

      const preparedDraft: ChatComposerDraft = {
        ...submittedDraft,
        clientMessageId: submittedDraft.clientMessageId &&
          UUID_CLIENT_MESSAGE_ID.test(submittedDraft.clientMessageId)
          ? submittedDraft.clientMessageId
          : createComposerClientMessageId(),
        dispatchMode,
      };
      updateComposerDraft((current) =>
        draftsMatch(current, submittedDraft) ? preparedDraft : current,
      );
      // The server may accept a request while its response is lost. Flush the
      // stable request key and route before invoking the async send handler.
      flushChatComposerDraftStore();
      return { draft: preparedDraft, dispatchMode };
    },
    [deepResearchEnabled, updateComposerDraft],
  );
  const [intentConfirmation, setIntentConfirmation] = useState({ userId: draftUserId, enabled: false });
  const intentConfirmationEnabled = intentConfirmation.userId === draftUserId && intentConfirmation.enabled;
  if (intentConfirmation.userId !== draftUserId) {
    setIntentConfirmation({ userId: draftUserId, enabled: false });
  }
  const setIntentConfirmationEnabled = (enabled: boolean) => setIntentConfirmation({ userId: draftUserId, enabled });
  const intentSubmissionRef = useRef(false);
  const restoredAttachmentMetadataRef = useRef<ChatSendAttachmentMetadata[] | null>(null);
  const restoredAttachmentBaselineRef = useRef<ChatSendAttachmentMetadata[] | null>(null);
  const latestIntentScopeRef = useRef({ key: composerDraftKey, userId: draftUserId, projectId, attachedFiles });
  useLayoutEffect(() => {
    latestIntentScopeRef.current = { key: composerDraftKey, userId: draftUserId, projectId, attachedFiles };
  }, [composerDraftKey, draftUserId, projectId, attachedFiles]);
  useEffect(() => {
    const expected = restoredAttachmentMetadataRef.current;
    if (!expected) return;
    const currentMetadata = attachedFiles.map((file) => ({
      name: file.name,
      size: file.size,
      type: file.type || "",
      lastModified: file.lastModified,
    }));
    const baseline = restoredAttachmentBaselineRef.current;
    if (
      baseline &&
      baseline.length === currentMetadata.length &&
      baseline.every(
        (attachment, index) =>
          attachment.name === currentMetadata[index]?.name &&
          attachment.size === currentMetadata[index]?.size &&
          attachment.type === currentMetadata[index]?.type &&
          attachment.lastModified === currentMetadata[index]?.lastModified,
      )
    ) {
      return;
    }
    restoredAttachmentBaselineRef.current = null;
    const matches =
      expected.length === attachedFiles.length &&
      expected.every(
        (attachment, index) => {
          const file = attachedFiles[index];
          return (
            file?.name === attachment.name &&
            file.size === attachment.size &&
            (file.type || "") === attachment.type &&
            file.lastModified === attachment.lastModified
          );
        },
      );
    if (!matches) {
      updateComposerDraft(
        (current) =>
          current.clientMessageId
            ? {
                ...current,
                clientMessageId: undefined,
                dispatchMode: undefined,
              }
            : current,
      );
      restoredAttachmentMetadataRef.current = null;
    }
  }, [attachedFiles, updateComposerDraft]);
  const value = composerDraft.content;
  const mentions = composerDraft.mentions;
  const activeCommand = composerDraft.activeCommand;
  const [freeModels, setFreeModels] = useState<FreeChatModel[]>([]);
  const [freeModelsStatus, setFreeModelsStatus] = useState<"loading" | "ready" | "error">("loading");
  useEffect(() => {
    if (!toolFreeMode) return;
    let stopped = false;
    let running = false;
    setFreeModels([]);
    setFreeModelsStatus("loading");
    const refresh = async () => {
      if (running) return;
      running = true;
      try {
        const response = await fetch("/api/python-proxy/llm/free-chat-models", { cache: "no-store" });
        if (!response.ok) throw new Error("free models unavailable");
        const result = await response.json();
        if (!Array.isArray(result.models)) throw new Error("invalid free models");
        if (!stopped) { setFreeModels(result.models); setFreeModelsStatus("ready"); }
      } catch {
        if (!stopped) { setFreeModels([]); setFreeModelsStatus("error"); }
      } finally { running = false; }
    };
    void refresh();
    const timer = window.setInterval(refresh, 10_000);
    return () => { stopped = true; window.clearInterval(timer); };
  }, [toolFreeMode, draftUserId]);
  const freeModel = freeModels.find((model) => model.eligible);
  const freeModelsTooltip = freeModelsStatus === "loading" ? "無料モデルの利用状況を取得中…"
    : freeModelsStatus === "error" ? "無料モデルの利用状況を取得できません"
    : freeModels.length === 0 ? "無料モデルがありません"
    : freeModels.map((model) => `${model.rank}. ${model.label}　${model.remaining_ratio == null ? "残量不明" : `残り ${Math.round(model.remaining_ratio * 100)}%`}${model.eligible ? "" : `（${freeModelUnavailableLabel(model.reason)}）`}`).join("\n");
  const [messageQueue, setMessageQueue] = useState<QueuedChatMessage[]>([]);
  // Tracks the server's completion signal for the queue: the last terminal key
  // seen, whether a confirmed completion is still waiting for `busy` to clear,
  // and the session/user the tracking belongs to.
  const queueScope = `${draftUserId ?? ""}\u0000${sessionId ?? ""}`;
  const [queueCompletion, setQueueCompletion] = useState({
    seenTerminalKey: generationTerminalKey,
    pending: false,
    scope: queueScope,
  });
  // The queue item whose dispatch has been decided; `seq` makes a re-queued
  // (same) item dispatchable again.
  const [queueDispatch, setQueueDispatch] = useState<{
    seq: number;
    item: QueuedChatMessage;
  } | null>(null);
  const lastQueueDispatchSeqRef = useRef(0);
  const prevSessionIdRef = useRef(sessionId ?? null);
  const previousDraftKeyRef = useRef(composerDraftKey);
  const promotedDraftRef = useRef<{
    sourceKey: string;
    targetKey: string;
    userId?: string | null;
    draft: ChatComposerDraft;
  } | null>(null);
  const [showSlashMenu, setShowSlashMenu] = useState(false);
  const [slashSelectionIndex, setSlashSelectionIndex] = useState(0);
  const [skillCommands, setSkillCommands] = useState<SkillSlashCommand[]>([]);
  const skillsFetchedRef = useRef(false);
  const skillsFetchedKeyRef = useRef<string | null>(null);
  const [isDragOver, setIsDragOver] = useState(false);
  const [showMentionMenu, setShowMentionMenu] = useState(false);
  const [mentionQuery, setMentionQuery] = useState("");
  // Keep the first render deterministic for SSR hydration.  Reading
  // localStorage in a state initializer lets the browser choose a different
  // profile than the server (for example, autonomous_work vs chat), which
  // changes GenerationProfileSelector's title/icon before hydration.  Promote
  // the persisted value only after the client has mounted.
  const clientHydrated = useSyncExternalStore(
    subscribeToBrowserOnlyValue,
    getHydratedSnapshot,
    getServerHydratedSnapshot,
  );
  const storedGenerationProfileRaw = useSyncExternalStore(
    subscribeToBrowserOnlyValue,
    () => safeLocalStorage.getItem(GENERATION_PROFILE_STORAGE_KEY),
    getServerStorageSnapshot,
  );
  // A profile chosen in this composer (or handed off from a task) overrides
  // the persisted one for the lifetime of the composer.
  const [generationProfileOverride, setLocalGenerationProfile] =
    useState<GenerationProfile | null>(null);
  const localGenerationProfile =
    generationProfileOverride ??
    normalizeGenerationProfile(storedGenerationProfileRaw) ??
    DEFAULT_GENERATION_PROFILE;
  const generationProfileHydrated = clientHydrated;
  const [generationProfileChangedByUser, setGenerationProfileChangedByUser] =
    useState(false);
  const [generationProfileMenuOpen, setGenerationProfileMenuOpen] =
    useState(false);
  const storedPlanningPolicyRaw = useSyncExternalStore(
    subscribeToBrowserOnlyValue,
    () => safeLocalStorage.getItem(PLANNING_POLICY_STORAGE_KEY),
    getServerStorageSnapshot,
  );
  const [planningPolicyOverride, setLocalPlanningPolicy] =
    useState<PlanningPolicy | null>(null);
  const localPlanningPolicy =
    planningPolicyOverride ??
    normalizePlanningPolicy(storedPlanningPolicyRaw) ??
    DEFAULT_PLANNING_POLICY;
  const planningPolicyHydrated = clientHydrated;
  const [planningPolicyMenuOpen, setPlanningPolicyMenuOpen] = useState(false);
  const [modelPickerOpen, setModelPickerOpen] = useState(false);
  const [toolsMenuOpen, setToolsMenuOpen] = useState(false);
  const [appContextPickerOpen, setAppContextPickerOpen] = useState(false);
  const textareaRef = useRef<HTMLTextAreaElement>(null);
  const fileInputRef = useRef<HTMLInputElement>(null);
  const slashMenuRef = useRef<HTMLDivElement>(null);
  const toolsMenuButtonRef = useRef<HTMLButtonElement>(null);
  const skipToolsMenuRefocusRef = useRef(false);
  const setComposerInputRef = useCallback(
    (element: HTMLTextAreaElement | null) => {
      // ChatComposerInput の先頭（通常テキスト）textareaだけを唯一の
      // composer参照として扱う。mount/unmount の双方で同期し、古い
      // textareaへショートカットやフォーカスを送り続けないようにする。
      textareaRef.current = element;
    },
    [],
  );
  const composerFinalFocus = useCallback(() => textareaRef.current, []);
  const shouldHandleComposerShortcuts = useCallback(
    (element: HTMLTextAreaElement) =>
      !isChatComposerCursorInCodeBlock(element.value, element.selectionStart),
    [],
  );
  useMarkdownShortcuts(textareaRef, {
    shouldHandle: shouldHandleComposerShortcuts,
  });
  const { snippets } = useSnippets();
  const { settings: userSettings, patch: patchUserSettings } =
    useUserSettings();
  const {
    state: snippetState,
    dismiss: dismissSnippetAutocomplete,
  } = useSnippetAutocomplete(
    textareaRef,
    snippets,
    { shouldHandle: shouldHandleComposerShortcuts },
  );
  const handleComposerCursorContextChange = useCallback(
    (_cursor: number, isCodeBlock: boolean) => {
      if (!isCodeBlock) return;
      setShowSlashMenu(false);
      setSlashSelectionIndex(0);
      setShowMentionMenu(false);
      setMentionQuery("");
      dismissSnippetAutocomplete();
    },
    [dismissSnippetAutocomplete],
  );
  const settingsGenerationProfile = useMemo(
    () => getSettingsGenerationProfile(userSettings),
    [userSettings],
  );
  const generationProfile =
    !generationProfileHydrated
      ? DEFAULT_GENERATION_PROFILE
      : generationProfileChangedByUser || !settingsGenerationProfile
        ? localGenerationProfile
        : settingsGenerationProfile;

  useEffect(() => {
    // The loaders drop an unreadable stored value; the values themselves are
    // read through useSyncExternalStore above.
    loadStoredGenerationProfile(safeLocalStorage);
    loadStoredPlanningPolicy(safeLocalStorage);
  }, []);


  // F-C is正: shared ("send") behaves as if not busy, so the common
  // submission path runs immediately. Personal ("queue" default) keeps
  // the steering/queue behavior.
  const isSteeringMode = busy && busySubmitBehavior !== "send";
  const isEmpty =
    value.trim().length === 0 && !isSteeringMode && attachedFiles.length === 0;
  const isEditingSlashCommand = value.startsWith("/") && !/\s/.test(value);
  const slashQuery = isEditingSlashCommand ? value.trim() : "";
  const filteredChatCommands = useMemo(
    () => filterChatCommands(slashQuery),
    [slashQuery],
  );
  const visibleSkillCommands = useMemo(
    () => filterVisibleChatSkillCommands(skillCommands),
    [skillCommands],
  );
  const filteredSkillCommands = useMemo(() => {
    const normalized = slashQuery.trim().toLowerCase();
    if (!normalized || normalized === "/") return visibleSkillCommands;
    return visibleSkillCommands.filter((item) =>
      item.command.toLowerCase().startsWith(normalized),
    );
  }, [slashQuery, visibleSkillCommands]);
  const slashMenuItems = useMemo<SlashMenuItem[]>(
    () => [
      ...filteredChatCommands.map((command) => ({
        kind: "chat" as const,
        command,
      })),
      ...filteredSkillCommands.map((command) => ({
        kind: "skill" as const,
        command,
      })),
    ],
    [filteredChatCommands, filteredSkillCommands],
  );
  const selectedSlashMenuIndex =
    slashMenuItems.length > 0
      ? Math.min(slashSelectionIndex, slashMenuItems.length - 1)
      : -1;
  const composerPlaceholder = activeCommand
    ? `${activeCommand.label}で実行する内容を入力...`
    : deepResearchEnabled
      ? "Deep Researchする質問を入力..."
      : "メッセージを入力... (/ でコマンド、@ でメンション)";
  const searchCommand = useMemo(() => {
    const command = findChatCommand("/search");
    return command?.kind === "capability" ? command : null;
  }, []);
  const webSearchActive = activeCommand?.capability === "web_search";
  const toolsMenuActive =
    intentConfirmationEnabled ||
    projectContextEnabled ||
    deepResearchEnabled ||
    webSearchActive ||
    toolFreeMode ||
    Boolean(appContext);

  useEffect(() => {
    textareaRef.current?.focus();
  }, []);

  useEffect(() => {
    if (!draftUserId) return;
    hydrateChatComposerDraft(freeModeKey, draftUserId);
    hydrateChatComposerDraft(composerDraftKey, draftUserId);
    gcChatComposerDrafts(draftUserId);
  }, [composerDraftKey, draftUserId]);

  // A failed send whose File bytes were not recoverable from IndexedDB can
  // still restore its text and stable client id. The user can reselect the
  // displayed attachment(s) before submitting again; never synthesize a File
  // from metadata alone.
  useEffect(() => {
    const handleRestore = (event: Event) => {
      const detail = (event as CustomEvent<ChatSendRestoreEventDetail>).detail;
      if (!detail || detail.userId !== draftUserId) return;
      const targetKey = detail.sessionId.startsWith("__new_chat_optimistic__:")
        ? NEW_CHAT_COMPOSER_DRAFT_KEY
        : detail.sessionId;
      if (targetKey !== composerDraftKey) return;
      const current = getChatComposerDraft(composerDraftKey, draftUserId);
      if (
        current.content.length > 0 &&
        current.clientMessageId !== detail.clientMessageId
      ) {
        return;
      }
      updateChatComposerDraft(
        composerDraftKey,
        () => ({
          ...current,
          content: detail.content,
          mentions: [...detail.mentions],
          clientMessageId: detail.clientMessageId,
          dispatchMode: "chat",
        }),
        draftUserId,
      );
      restoredAttachmentMetadataRef.current = [...detail.attachments];
      restoredAttachmentBaselineRef.current = attachedFiles.map((file) => ({
        name: file.name,
        size: file.size,
        type: file.type || "",
        lastModified: file.lastModified,
      }));
      if (detail.attachments.length > 0) {
        toast.info("元の添付ファイルを再選択してから送信してください");
      }
      requestAnimationFrame(() => textareaRef.current?.focus());
    };
    window.addEventListener(CHAT_SEND_RESTORE_EVENT, handleRestore);
    return () => window.removeEventListener(CHAT_SEND_RESTORE_EVENT, handleRestore);
  }, [attachedFiles, composerDraftKey, draftUserId, updateComposerDraft]);

  useEffect(() => {
    const previousDraftKey = previousDraftKeyRef.current;
    const authorizedPromotion = promotedDraftRef.current;
    // A blank Chat route can be opened beside any existing conversation. Only
    // the send path that received onSessionPromoted may move that draft to the
    // created session; ordinary navigation must leave __new_chat__ untouched.
    if (
      previousDraftKey === NEW_CHAT_COMPOSER_DRAFT_KEY &&
      composerDraftKey !== NEW_CHAT_COMPOSER_DRAFT_KEY &&
      authorizedPromotion?.sourceKey === previousDraftKey &&
      authorizedPromotion.targetKey === composerDraftKey &&
      authorizedPromotion.userId === draftUserId
    ) {
      const sourceDraft = getChatComposerDraft(
        NEW_CHAT_COMPOSER_DRAFT_KEY,
        draftUserId,
      );
      promoteNewChatComposerDraft(composerDraftKey, draftUserId);
      if (!draftsMatch(sourceDraft, EMPTY_CHAT_COMPOSER_DRAFT)) {
        promotedDraftRef.current = {
          sourceKey: NEW_CHAT_COMPOSER_DRAFT_KEY,
          targetKey: composerDraftKey,
          userId: draftUserId,
          draft: sourceDraft,
        };
      }
    }
    previousDraftKeyRef.current = composerDraftKey;
  }, [composerDraftKey, draftUserId]);

  // A task handoff carries a draft and optionally its generation profile. The
  // pending handoff is observed (not consumed) during render so its profile is
  // applied as a state adjustment; the effect below consumes it and fills the
  // draft. Keying the effect on the observed handoff keeps the consume after
  // the render that applied the profile, including right after hydration.
  const draftHandoffRaw = useSyncExternalStore(
    subscribeToBrowserOnlyValue,
    () => (sessionId ? peekChatDraftHandoffRaw(safeSessionStorage, sessionId) : null),
    getServerStorageSnapshot,
  );
  const [appliedDraftHandoff, setAppliedDraftHandoff] = useState<string | null>(
    null,
  );
  if (sessionId && draftHandoffRaw) {
    const handoffIdentity = `${sessionId}\u0000${draftHandoffRaw}`;
    if (appliedDraftHandoff !== handoffIdentity) {
      setAppliedDraftHandoff(handoffIdentity);
      const handoffProfile = parseChatDraftHandoff(draftHandoffRaw)?.generationProfile;
      if (handoffProfile) {
        setLocalGenerationProfile(handoffProfile);
        setGenerationProfileChangedByUser(true);
      }
    }
  }

  useEffect(() => {
    if (!sessionId || !draftHandoffRaw) return;
    const draft = takeChatDraftHandoff(safeSessionStorage, sessionId);
    if (!draft) return;

    setValue(draft.content);
    requestAnimationFrame(() => {
      const textarea = textareaRef.current;
      if (!textarea) return;
      textarea.focus();
      textarea.style.height = "auto";
      const lineHeight = 24;
      const maxHeight = lineHeight * 5;
      textarea.style.height = `${Math.min(textarea.scrollHeight, maxHeight)}px`;
    });
  }, [draftHandoffRaw, sessionId, setValue]);

  useEffect(() => {
    if (!settingsGenerationProfile) return;
    saveStoredGenerationProfile(safeLocalStorage, settingsGenerationProfile);
  }, [settingsGenerationProfile]);

  const handleGenerationProfileChange = useCallback(
    (nextProfile: GenerationProfile) => {
      setGenerationProfileChangedByUser(true);
      setLocalGenerationProfile(nextProfile);
      saveStoredGenerationProfile(safeLocalStorage, nextProfile);
      void patchUserSettings({
        chat: {
          generation_profile: nextProfile,
        },
      }).catch((err) => {
        console.warn("生成プロファイルの保存に失敗:", err);
      });
    },
    [patchUserSettings],
  );

  const handlePlanningPolicyChange = useCallback((nextPolicy: PlanningPolicy) => {
    setLocalPlanningPolicy(nextPolicy);
    saveStoredPlanningPolicy(safeLocalStorage, nextPolicy);
    void patchUserSettings({
      chat: {
        planning_policy: nextPolicy,
      },
    }).catch((err) => {
      console.warn("計画ポリシーの保存に失敗:", err);
    });
  }, [patchUserSettings]);

  useEffect(() => {
    const handleShortcut = (event: KeyboardEvent) => {
      // Only the visible composer owns the window-level shortcuts; several
      // composers can be mounted at once (main chat + AoiDots).
      if (event.defaultPrevented || !isComposerShortcutOwner(composerRootRef.current)) return;
      const action = getChatComposerShortcutAction(event);
      if (!action) return;

      event.preventDefault();
      if (action === "project_context") {
        onProjectContextToggle?.(!projectContextEnabled);
        return;
      }
      if (action === "generation_profile_menu") {
        setGenerationProfileMenuOpen(true);
        return;
      }
      if (action === "chat_picker") {
        // Ctrl+Shift+M toggles the unified picker window (the same window
        // the chip opens), for runtime and runtime-less composers alike.
        // 閉じたあとのフォーカス復帰は Popover の finalFocus に任せる。
        setModelPickerOpen((current) => !current);
        return;
      }
      if (action === "tools_menu") {
        if (!disabled && !isSteeringMode) setToolsMenuOpen(true);
        return;
      }

      if (webSearchActive) {
        setActiveCommand(null);
        toast.success("Web検索を解除しました");
      } else if (searchCommand) {
        setActiveCommand(searchCommand);
        toast.success("Web検索を次の送信に適用します");
      } else {
        toast.error("Web検索コマンドが見つかりません");
      }
    };
    window.addEventListener("keydown", handleShortcut);
    return () => window.removeEventListener("keydown", handleShortcut);
  }, [
    onProjectContextToggle,
    projectContextEnabled,
    searchCommand,
    disabled,
    isSteeringMode,
    webSearchActive,
    setActiveCommand,
  ]);

  // テキストエリアの高さ自動調整
  const adjustHeight = useCallback(() => {
    const textarea = textareaRef.current;
    if (!textarea) return;
    textarea.style.height = "auto";
    const lineHeight = 24;
    const maxHeight = lineHeight * 5;
    textarea.style.height = `${Math.min(textarea.scrollHeight, maxHeight)}px`;
  }, []);

  useEffect(() => {
    adjustHeight();
  }, [value, adjustHeight]);

  // WebSocket切断や送信失敗による busy=false は生成完了ではない。
  // サーバーが完了を確認した明示シグナルを受けた時だけ、キュー先頭を送る。
  // 「どのキューを送るか」は props と state だけで決まるので render 中に確定
  // し（キューから外すのも同じ更新）、実際の onSend は下の effect で行う。
  let nextQueueCompletion = queueCompletion;
  if (
    generationTerminalKey &&
    nextQueueCompletion.seenTerminalKey !== generationTerminalKey
  ) {
    nextQueueCompletion = {
      ...nextQueueCompletion,
      seenTerminalKey: generationTerminalKey,
      pending: true,
    };
  }
  if (!busy && nextQueueCompletion.pending) {
    nextQueueCompletion = { ...nextQueueCompletion, pending: false };
    const [queueHead, ...queueRest] = messageQueue;
    // セッション切り替えと同一レンダーで busy が false になった場合、
    // 旧セッションのキューを現行セッションへ誤送信しないようガードする。
    // 不一致なら送らず、後続のクリア effect に破棄させる。
    if (queueHead && queueHead.sessionId === (sessionId ?? null)) {
      setMessageQueue(queueRest);
      setQueueDispatch((current) => ({
        seq: (current?.seq ?? 0) + 1,
        item: queueHead,
      }));
    }
  }
  if (nextQueueCompletion.scope !== queueScope) {
    // セッション/利用者が変わった時点の完了通知だけを同期する。完了通知の
    // たびに切り替えると、busy解除待ちの通知を消してしまう。
    nextQueueCompletion = {
      seenTerminalKey: generationTerminalKey,
      pending: false,
      scope: queueScope,
    };
  }
  if (nextQueueCompletion !== queueCompletion) {
    setQueueCompletion(nextQueueCompletion);
  }

  useEffect(() => {
    if (!queueDispatch || lastQueueDispatchSeqRef.current === queueDispatch.seq) {
      return;
    }
    lastQueueDispatchSeqRef.current = queueDispatch.seq;
    const next = queueDispatch.item;
    const args = [
      next.content,
      next.attachedFiles.length > 0 ? next.attachedFiles : undefined,
      next.mentions.length ? next.mentions : undefined,
      next.generationProfile,
      next.capabilities.length ? next.capabilities : undefined,
      next.toolsRequired,
    ] as const;
    let result: ReturnType<ChatComposerProps["onSend"]>;
    try {
      result = next.draftSnapshot.toolFreeMode
        ? onSend(...args, next.appContext ?? undefined, {
            freeModelsOnly: true,
            generationProfileChangedByUser: next.generationProfileChangedByUser,
          })
        : next.generationProfileChangedByUser
        ? onSend(...args, next.appContext ?? undefined, {
            generationProfileChangedByUser: true,
          })
        : next.appContext
          ? onSend(...args, next.appContext, {
              generationProfileChangedByUser:
                next.generationProfileChangedByUser,
            })
          : onSend(...args);
    } catch {
      result = false;
    }
    void Promise.resolve(result)
      .then((accepted) => {
        if (
          accepted !== false &&
          accepted !== "failed" &&
          accepted !== "pending"
        ) {
          // enqueue 時点で composer から切り離しているが、controlled
          // parent が遅延している場合に備え、当該 queue item の分だけ
          // 条件付きで掃除する。送信後に追加された新しい添付は残す。
          onAttachedFilesChange((current) =>
            removeQueuedAttachments(current, next.attachedFiles),
          );
          // キュー専用スコープは送信成功を確認してから削除する。
          clearChatComposerDraft(next.draftStorageKey, draftUserId);
          return;
        }
        // キューから取り出した直後に dispatch が失敗/保留になっても、
        // 新しい入力が始まっていない場合は元のdraftを再表示する。
        const current = getChatComposerDraft(
          next.draftRestoreKey,
          draftUserId,
        );
        const hasNewDraft =
          current.content.length > 0 ||
          current.mentions.length > 0 ||
          current.activeCommand !== null ||
          current.toolFreeMode;
        const isCurrentSession = next.sessionId === (sessionId ?? null);
        if (hasNewDraft && isCurrentSession) {
          // 別入力を上書きせず、失敗したキューを先頭へ戻して再試行可能にする。
          setMessageQueue((prev) =>
            prev.some((item) => item.id === next.id) ? prev : [next, ...prev],
          );
          return;
        }
        clearChatComposerDraft(next.draftStorageKey, draftUserId);
        if (hasNewDraft) return;
        // queue item を draft として再表示する場合、File は localStorage
        // に保存できないため、メモリ上でのみ元の添付を復元する。
        onAttachedFilesChange((current) =>
          appendQueuedAttachments(current, next.attachedFiles),
        );
        updateChatComposerDraft(
          next.draftRestoreKey,
          () => next.draftSnapshot,
          draftUserId,
        );
      })
      .catch(() => {
        const current = getChatComposerDraft(
          next.draftRestoreKey,
          draftUserId,
        );
        const hasNewDraft =
          current.content.length > 0 ||
          current.mentions.length > 0 ||
          current.activeCommand !== null ||
          current.toolFreeMode;
        const isCurrentSession = next.sessionId === (sessionId ?? null);
        if (hasNewDraft && isCurrentSession) {
          setMessageQueue((prev) =>
            prev.some((item) => item.id === next.id) ? prev : [next, ...prev],
          );
          return;
        }
        clearChatComposerDraft(next.draftStorageKey, draftUserId);
        if (hasNewDraft) return;
        onAttachedFilesChange((current) =>
          appendQueuedAttachments(current, next.attachedFiles),
        );
        updateChatComposerDraft(
          next.draftRestoreKey,
          (current) =>
            current.content || current.mentions.length > 0
              ? current
              : next.draftSnapshot,
          draftUserId,
        );
      });
  }, [
    draftUserId,
    onAttachedFilesChange,
    onSend,
    queueDispatch,
    sessionId,
  ]);

  // 新規会話の初回作成(null→ID)では作成待ち中のキューを新しいIDへ引き継ぐ。
  // それ以外のセッション切り替えでは旧セッション分だけを破棄する。
  useEffect(() => {
    const currentSessionId = sessionId ?? null;
    const previousSessionId = prevSessionIdRef.current;
    prevSessionIdRef.current = currentSessionId;
    setMessageQueue((prev) => {
      const keepItem = (item: QueuedChatMessage): boolean =>
        previousSessionId === null && currentSessionId !== null
          ? item.sessionId === null || item.sessionId === currentSessionId
          : item.sessionId === currentSessionId;
      for (const item of prev) {
        if (!keepItem(item)) {
          clearChatComposerDraft(item.draftStorageKey, draftUserId);
        }
      }
      if (previousSessionId === null && currentSessionId !== null) {
        return prev
          .map((item) =>
            item.sessionId === null
              ? { ...item, sessionId: currentSessionId }
              : item,
          )
          .filter((item) => item.sessionId === currentSessionId);
      }
      return prev.filter((item) => item.sessionId === currentSessionId);
    });
  }, [draftUserId, sessionId]);

  // プロジェクト復元前の projectId=undefined と復元後の projectId で
  // 二重取得しないよう、スコープ確定まで待ってから一度だけ取得する。
  useEffect(() => {
    if (!projectScopeReady) return;
    const fetchKey = projectId ?? "";
    if (skillsFetchedKeyRef.current === fetchKey) return;
    skillsFetchedKeyRef.current = fetchKey;

    let cancelled = false;
    skillsFetchedRef.current = true;
    fetchSkillSlashCommands(projectId)
      .then((commands) => {
        if (!cancelled) setSkillCommands(commands);
      })
      .catch((err) => {
        console.warn("スキル一覧の取得に失敗:", err);
        if (!cancelled) {
          skillsFetchedRef.current = false;
          // 失敗したキーは記録し直さず、次の機会に再取得できるようにする。
          if (skillsFetchedKeyRef.current === fetchKey) {
            skillsFetchedKeyRef.current = null;
          }
        }
      });
    return () => {
      cancelled = true;
    };
  }, [projectId, projectScopeReady]);

  useEffect(() => {
    if (!showSlashMenu || selectedSlashMenuIndex < 0) return;
    const el = slashMenuRef.current?.querySelector<HTMLElement>(
      `[data-slash-command-index="${selectedSlashMenuIndex}"]`,
    );
    el?.scrollIntoView({ block: "nearest" });
  }, [selectedSlashMenuIndex, showSlashMenu]);

  const clearComposerAfterSendStart = useCallback(
    (submittedDraft?: ChatComposerDraft, intentFiles?: readonly File[], intentTargetKey?: string) => {
      const currentDraft = getChatComposerDraft(composerDraftKey, draftUserId);
      // 送信開始後に同じキーへ新しい入力が入っていたら、それを消さない。
      if (!submittedDraft || draftsMatch(currentDraft, submittedDraft)) {
        clearChatComposerDraft(composerDraftKey, draftUserId);
      }

      // null セッションの下書きが送信中に新しいセッションへ promote された
      // 場合は、送信単位で記録した target だけを確認して消す。現在の
      // composerDraftKey を無条件に消すと、切替先で入力した下書きを失う。
      const promoted = promotedDraftRef.current;
      if (
        promoted &&
        promoted.userId === draftUserId &&
        (!intentFiles || promoted.targetKey === intentTargetKey) &&
        (!submittedDraft || draftsMatch(promoted.draft, submittedDraft))
      ) {
        const promotedCurrent = getChatComposerDraft(
          promoted.targetKey,
          promoted.userId,
        );
        if (!submittedDraft || draftsMatch(promotedCurrent, submittedDraft)) {
          clearChatComposerDraft(promoted.targetKey, promoted.userId);
        }
        // promote の target 保存に失敗して source が残っている場合にも、
        // 送信対象と同じ内容だけを消す。別入力が始まっていれば保持する。
        const sourceCurrent = getChatComposerDraft(
          promoted.sourceKey,
          promoted.userId,
        );
        if (
          !submittedDraft ||
          draftsMatch(sourceCurrent, submittedDraft) ||
          draftsMatch(sourceCurrent, EMPTY_CHAT_COMPOSER_DRAFT)
        ) {
          clearChatComposerDraft(promoted.sourceKey, promoted.userId);
        }
        promotedDraftRef.current = null;
      }

      if (!intentFiles) {
        onAttachedFilesChange([]);
      } else if (latestIntentScopeRef.current.userId === draftUserId &&
          (latestIntentScopeRef.current.key === composerDraftKey ||
           latestIntentScopeRef.current.key === intentTargetKey)) {
        onAttachedFilesChange((current) => removeQueuedAttachments(current, intentFiles));
      }
      requestAnimationFrame(() => {
        if (textareaRef.current) {
          textareaRef.current.style.height = "auto";
          textareaRef.current.focus();
        }
      });
    },
    [composerDraftKey, draftUserId, onAttachedFilesChange],
  );

  const invokeSend = useCallback(
    (
      submittedDraft: ChatComposerDraft | undefined,
      clearAfterAccepted: boolean,
      ...args: Parameters<ChatComposerProps["onSend"]>
    ) => {
      const preparedDispatch = prepareComposerDispatch(
        submittedDraft,
        args[4],
      );
      submittedDraft = preparedDispatch.draft;
      let restoreDraftKey = composerDraftKey;
      let promotionSourceScope: typeof latestIntentScopeRef.current | null = null;
      const sendArgs: Parameters<ChatComposerProps["onSend"]> = [...args];
      const sendOptions: ChatComposerSendOptions = { ...args[7] };
      if (toolFreeMode) {
        sendOptions.freeModelsOnly = true;
      }
      if (generationProfileChangedByUser) {
        sendOptions.generationProfileChangedByUser = true;
      }
      if (submittedDraft?.clientMessageId) {
        sendOptions.clientMessageId = submittedDraft.clientMessageId;
      }
      if (
        submittedDraft?.dispatchMode ||
        preparedDispatch.dispatchMode === "deep_research"
      ) {
        sendOptions.dispatchMode =
          submittedDraft?.dispatchMode ?? preparedDispatch.dispatchMode;
      }
      if (args[7] || Object.keys(sendOptions).length > 0) {
        sendArgs[7] = sendOptions;
      }
      const isNewChatDraftSubmission =
        Boolean(
          submittedDraft &&
            clearAfterAccepted &&
            composerDraftKey === NEW_CHAT_COMPOSER_DRAFT_KEY,
        );
      if (submittedDraft && isNewChatDraftSubmission) {
        // Persist the captured input before an async create/defaults wait. The
        // live composer is cleared synchronously below; this snapshot is used
        // only by explicit legacy failure restoration.
        flushChatComposerDraftStore();
        sendArgs[7] = {
          ...sendOptions,
          ...(submittedDraft.clientMessageId
            ? { clientMessageId: submittedDraft.clientMessageId }
            : {}),
          onSessionPromoted: (createdSessionId) => {
            const currentScope = latestIntentScopeRef.current;
            const currentDraft = getChatComposerDraft(
              composerDraftKey,
              draftUserId,
            );
            if (
              currentScope.userId === draftUserId &&
              currentScope.key === composerDraftKey &&
              (draftsMatch(currentDraft, submittedDraft) ||
                draftsMatch(currentDraft, EMPTY_CHAT_COMPOSER_DRAFT))
            ) {
              restoreDraftKey = createdSessionId;
              promotionSourceScope = currentScope;
              promotedDraftRef.current = {
                sourceKey: composerDraftKey,
                targetKey: createdSessionId,
                userId: draftUserId,
                draft: submittedDraft,
              };
            }
            args[7]?.onSessionPromoted?.(createdSessionId);
          },
        };
      }
      const submittedFiles = [...(args[1] ?? [])];
      const isDeepResearchSubmission =
        preparedDispatch.dispatchMode === "deep_research";
      const clearImmediately =
        clearAfterAccepted && !isDeepResearchSubmission;
      let result: ReturnType<ChatComposerProps["onSend"]>;
      try {
        // The send handler snapshots the selected New Chat route synchronously.
        // Clearing the draft also clears that selection, so clear after capture
        // and before waiting for session creation or dispatch.
        result = onSend(...sendArgs);
        if (clearImmediately) {
          clearComposerAfterSendStart(submittedDraft);
        }
      } catch {
        if (clearImmediately && submittedDraft) {
          const currentDraft = getChatComposerDraft(
            restoreDraftKey,
            draftUserId,
          );
          if (draftsMatch(currentDraft, EMPTY_CHAT_COMPOSER_DRAFT)) {
            updateChatComposerDraft(
              restoreDraftKey,
              () => submittedDraft,
              draftUserId,
            );
            flushChatComposerDraftStore();
            if (submittedFiles.length > 0) {
              onAttachedFilesChange(
                (current) => appendQueuedAttachments(current, submittedFiles),
                restoreDraftKey,
              );
            }
          }
        }
        return;
      }
      const restoreAfterFailure = () => {
        if (!clearImmediately || !submittedDraft) return;
        const currentScope = latestIntentScopeRef.current;
        if (currentScope.userId !== draftUserId ||
            (currentScope.key !== restoreDraftKey && currentScope !== promotionSourceScope)) return;
        if (currentScope.key !== restoreDraftKey &&
            !draftsMatch(getChatComposerDraft(currentScope.key, draftUserId), EMPTY_CHAT_COMPOSER_DRAFT)) return;
        const currentDraft = getChatComposerDraft(restoreDraftKey, draftUserId);
        // A failed send may return after a new message has been composed.
        // Restore only into its still-visible empty draft; never overwrite it.
        if (!draftsMatch(currentDraft, EMPTY_CHAT_COMPOSER_DRAFT)) return;
        updateChatComposerDraft(restoreDraftKey, () => submittedDraft, draftUserId);
        flushChatComposerDraftStore();
        if (submittedFiles.length > 0) {
          onAttachedFilesChange((current) => appendQueuedAttachments(current, submittedFiles), restoreDraftKey);
        }
      };
      // Preserve the historical synchronous rejection contract for callers
      // that return false/failed directly. This also makes a validation or
      // preflight rejection visibly restorable in the same event turn.
      if (result === false || result === "failed") {
        restoreAfterFailure();
      }

      void Promise.resolve(result)
        .then((accepted) => {
          if (accepted === false || accepted === "failed") {
            restoreAfterFailure();
            return;
          }
          if (accepted === "retained") {
            // The optimistic bubble/outbox owns retry recovery. Keep the
            // composer empty so retrying cannot create a second client id.
            promotedDraftRef.current = null;
            return;
          }
          // pending has not settled; do not offer a duplicate retry yet.
          if (accepted === "pending") return;
          if (clearImmediately) {
            // A promoted new-chat scope temporarily contains the snapshot so
            // that a failure can restore it. Once the send is accepted, clear
            // that exact promoted scope as well.
            if (isNewChatDraftSubmission) {
              clearComposerAfterSendStart(
                submittedDraft,
                undefined,
                restoreDraftKey,
              );
            }
            return;
          }
          // Legacy void callbacks retain their successful-send behavior.
          if (clearAfterAccepted) {
            clearComposerAfterSendStart(submittedDraft);
          }
        })
        .catch(restoreAfterFailure);
    },
    [toolFreeMode, clearComposerAfterSendStart, composerDraftKey, draftUserId,
      generationProfileChangedByUser, onAttachedFilesChange, onSend,
      prepareComposerDispatch],
  );

  const enqueue = useCallback((candidate?: ChatIntentCandidate): boolean => {
    const text = value.trim();
    const allowsAttachmentOnlySubmission =
      activeCommand?.capability === "work_intake" && attachedFiles.length > 0;
    if (
      !text &&
      activeCommand?.capability !== "aoitalk_help" &&
      !allowsAttachmentOnlySubmission
    ) {
      return false;
    }
    const submission = resolveChatCommandSubmission(
      value,
      activeCommand,
      attachedFiles.length > 0,
    );
    if (submission.error) {
      toast.error(submission.error);
      return false;
    }
    const id = createQueueId();
    const draftSnapshot: ChatComposerDraft = {
      content: value,
      mentions: [...mentions],
      activeCommand,
      toolFreeMode,
    };
    const draftStorageKey = `${composerDraftKey}::queued:${id}`;
    // 通常の composer draft を空にしても、送信完了までは専用スコープへ
    // snapshot を保持する。失敗時は queue effect がこの snapshot を復元する。
    updateChatComposerDraft(draftStorageKey, () => draftSnapshot, draftUserId);
    setMessageQueue((prev) => [
      ...prev,
      {
        id,
        sessionId: sessionId ?? null,
        content: candidate ? appendChatIntent(submission.content, candidate) : submission.content,
        attachedFiles: [...attachedFiles],
        generationProfile,
        generationProfileChangedByUser,
        mentions: [...mentions],
        capabilities: submission.capabilities ?? [],
        toolsRequired: resolveChatToolsRequired(
          submission.capabilities,
          toolFreeMode,
        ),
        appContext,
        draftSnapshot,
        draftStorageKey,
        draftRestoreKey: composerDraftKey,
      },
    ]);
    // 添付はこの送信単位へ消費する。キューに移した後も composer に残すと、
    // 次の入力へ同じ screenshot/file が意図せず再添付されてしまう。
    onAttachedFilesChange([]);
    setValue("");
    setActiveCommand(null);
    setMentions([]);
    requestAnimationFrame(() => {
      if (textareaRef.current) {
        textareaRef.current.style.height = "auto";
        textareaRef.current.focus();
      }
    });
    return true;
  }, [
    appContext,
    attachedFiles,
    composerDraftKey,
    draftUserId,
    value,
    activeCommand,
    generationProfile,
    generationProfileChangedByUser,
    mentions,
    onAttachedFilesChange,
    sessionId,
    toolFreeMode,
    setActiveCommand,
    setMentions,
    setToolFreeMode,
    setValue,
  ]);

  const handleIntentSend = useCallback(async (
    candidate: ChatIntentCandidate,
    onSessionPromoted: (sessionId: string) => void,
  ): Promise<boolean> => {
    if (intentSubmissionRef.current || (disabled && !isSteeringMode) || !projectScopeReady || !draftUserId || !value.trim() || /^\/masking(?:\s|$)/i.test(value.trim())) return false;
    const submission = resolveChatCommandSubmission(value, activeCommand, attachedFiles.length > 0);
    if (submission.error) { toast.error(submission.error); return false; }
    if (submission.capabilities.includes("work_intake") && attachedFiles.length > 0 && !projectId) {
      toast.error("/inbox の添付は保存先プロジェクトを選択してから送信してください");
      return false;
    }
    intentSubmissionRef.current = true;
    if (isSteeringMode) {
      try { return enqueue(candidate); }
      finally { intentSubmissionRef.current = false; }
    }
    const currentSubmittedDraft: ChatComposerDraft = {
      content: value,
      mentions: [...mentions],
      activeCommand,
      toolFreeMode,
      clientMessageId: composerDraft.clientMessageId,
      dispatchMode: composerDraft.dispatchMode,
    };
    const preparedDispatch = prepareComposerDispatch(
      currentSubmittedDraft,
      submission.capabilities,
    );
    const submittedDraft = preparedDispatch.draft ?? currentSubmittedDraft;
    const submittedFiles = [...attachedFiles];
    let intentTargetKey: string | undefined;
    const args = [appendChatIntent(submission.content, candidate), submittedFiles.length ? submittedFiles : undefined,
      mentions.length ? mentions : undefined, generationProfile, submission.capabilities,
      resolveChatToolsRequired(submission.capabilities, toolFreeMode)] as const;
    try {
      const isNewChatIntent = composerDraftKey === NEW_CHAT_COMPOSER_DRAFT_KEY && !sessionId;
      const options: ChatComposerSendOptions = {
        ...(toolFreeMode ? { freeModelsOnly: true } : {}),
        ...(generationProfileChangedByUser
          ? { generationProfileChangedByUser: true }
          : {}),
        ...(submittedDraft.clientMessageId
          ? { clientMessageId: submittedDraft.clientMessageId }
          : {}),
        ...(submittedDraft.dispatchMode
          ? { dispatchMode: submittedDraft.dispatchMode }
          : preparedDispatch.dispatchMode === "deep_research"
            ? { dispatchMode: preparedDispatch.dispatchMode }
            : {}),
        onSessionPromoted: (createdSessionId) => {
          const currentScope = latestIntentScopeRef.current;
          const currentDraft = getChatComposerDraft(composerDraftKey, draftUserId);
          if (composerDraftKey !== NEW_CHAT_COMPOSER_DRAFT_KEY ||
              currentScope.key !== composerDraftKey || currentScope.userId !== draftUserId ||
              currentScope.projectId !== projectId ||
              currentScope.attachedFiles.length !== submittedFiles.length ||
              currentScope.attachedFiles.some((file, index) => file !== submittedFiles[index]) ||
              (!draftsMatch(currentDraft, submittedDraft) &&
                !draftsMatch(currentDraft, EMPTY_CHAT_COMPOSER_DRAFT))) return;
          onAttachmentsPromoted?.(createdSessionId, submittedFiles);
          intentTargetKey = createdSessionId;
          promotedDraftRef.current = {
            sourceKey: composerDraftKey, targetKey: createdSessionId, userId: draftUserId, draft: submittedDraft,
          };
          onSessionPromoted(createdSessionId);
        },
      };
      let sendResult: ReturnType<ChatComposerProps["onSend"]>;
      try {
        // Invoke first so the optimistic bubble is created synchronously. The
        // returned promise is observed below; it must not delay clearing the
        // captured intent snapshot.
        sendResult = onSend(...args, appContext ?? undefined, options);
      } catch {
        return false;
      }
      const locallyAccepted = sendResult !== false && sendResult !== "failed";
      if (!locallyAccepted) return false;

      // Keep source Files available for new-chat promotion: promoteAttachedFiles
      // needs the original File identities. The source draft is still cleared
      // immediately for regular sends; Deep Research keeps its durable request
      // draft until the server confirms acceptance.
      const isDeepResearchSubmission =
        preparedDispatch.dispatchMode === "deep_research";
      if (isNewChatIntent) {
        if (!isDeepResearchSubmission) {
          clearChatComposerDraft(composerDraftKey, draftUserId);
          requestAnimationFrame(() => textareaRef.current?.focus());
        }
      } else if (!isDeepResearchSubmission) {
        clearComposerAfterSendStart(submittedDraft, submittedFiles, intentTargetKey);
      }
      const restoreIntentFailure = () => {
        const currentScope = latestIntentScopeRef.current;
        const restoreDraftKey = intentTargetKey ?? composerDraftKey;
        const sameSubmittedFiles =
          currentScope.attachedFiles.length === submittedFiles.length &&
          currentScope.attachedFiles.every(
            (file, index) => file === submittedFiles[index],
          );
        if (
          currentScope.userId !== draftUserId ||
          (!intentTargetKey && currentScope.key !== composerDraftKey) ||
          !draftsMatch(
            getChatComposerDraft(restoreDraftKey, draftUserId),
            EMPTY_CHAT_COMPOSER_DRAFT,
          )
        ) return;
        updateChatComposerDraft(
          restoreDraftKey,
          () => submittedDraft,
          draftUserId,
        );
        flushChatComposerDraftStore();
        if (
          !isNewChatIntent &&
          submittedFiles.length > 0 &&
          sameSubmittedFiles &&
          currentScope.key === restoreDraftKey
        ) {
          onAttachedFilesChange((existing) => appendQueuedAttachments(existing, submittedFiles));
        }
        toast.error("送信に失敗しました。入力を戻しました。もう一度送信してください。");
      };
      try {
        const accepted = await sendResult;
        if (accepted === false || accepted === "failed") {
          restoreIntentFailure();
          return false;
        }
        if (accepted === "retained") {
          promotedDraftRef.current = null;
          if (preparedDispatch.dispatchMode === "deep_research") return true;
        }
        clearComposerAfterSendStart(submittedDraft, submittedFiles, intentTargetKey);
        return true;
      } catch {
        restoreIntentFailure();
        return false;
      }
    } finally { intentSubmissionRef.current = false; }
  }, [activeCommand, appContext, attachedFiles, clearComposerAfterSendStart,
    composerDraft.clientMessageId, composerDraft.dispatchMode, disabled, enqueue,
    generationProfile, generationProfileChangedByUser, isSteeringMode,
    mentions, onAttachedFilesChange, onSend,
    onAttachmentsPromoted, prepareComposerDispatch, projectId, projectScopeReady,
    composerDraftKey, draftUserId, sessionId, toolFreeMode, value]);
  const intent = useChatIntent({
    text: value,
    draftKey: composerDraftKey,
    scopeKey: JSON.stringify([draftUserId, activeCommand, mentions, toolFreeMode, appContext,
      attachedFiles.map(getIntentAttachmentId)]),
    sessionId, projectId,
    enabled: intentConfirmationEnabled && (!disabled || isSteeringMode) && projectScopeReady && Boolean(draftUserId) && !/^\/masking(?:\s|$)/i.test(value.trim()),
    onSend: handleIntentSend,
  });

  const openIntent = intent.open;
  const handleSend = useCallback(
    (options?: { steerImmediately?: boolean }) => {
      if (intentSubmissionRef.current) return;
      // scope is正: 共有busy ("send") でも明示Ctrl+Enterはsteerへ。
      // isSteeringMode=false のため既存のsteer分岐は到達不能で、共通pathへ
      // 落ちて通常送信になっていた。Helpはsteerへ降格せず共通pathへ進む。
      // idle時はsteer対象の生成がないため従来通り通常送信のまま。
      if (busy && busySubmitBehavior === "send" && options?.steerImmediately) {
        const text = value.trim();
        const helpCommandSelected =
          activeCommand?.capability === "aoitalk_help";
        const helpCommandTyped = isChatHelpCommand(text);
        if (!helpCommandSelected && !helpCommandTyped) {
          if (!text) return;
          if (!onSteer) return;
          onSteer(text);
          setValue("");
          requestAnimationFrame(() => {
            if (textareaRef.current) {
              textareaRef.current.style.height = "auto";
              textareaRef.current.focus();
            }
          });
          return;
        }
      }
      if (isSteeringMode && busySubmitBehavior === "block") return;
      if (isSteeringMode) {
        const text = value.trim();
        const helpCommandSelected =
          activeCommand?.capability === "aoitalk_help";
        const helpCommandTyped = isChatHelpCommand(text);
        const helpCommandActive = helpCommandSelected || helpCommandTyped;
        if (!text && !helpCommandActive) return;
        // Help is a reserved one-turn capability.  Even while another
        // generation is active, never downgrade a menu-selected Help request
        // to the steer protocol (which carries plain text only and would
        // lose the trusted Guide grounding metadata).
        if (options?.steerImmediately && !helpCommandActive) {
          if (!text) return;
          if (!onSteer) return;
          onSteer(text);
          setValue("");
          requestAnimationFrame(() => {
            if (textareaRef.current) {
              textareaRef.current.style.height = "auto";
              textareaRef.current.focus();
            }
          });
          // steer と send は排他。steer したら共通送信パスへは進まない。
          return;
        } else if (intentConfirmationEnabled && text && !/^\/masking(?:\s|$)/i.test(text)) {
          openIntent();
          return;
        } else if (disabled) {
          // scope is正: disabled は真の入力block（session不一致 /
          // hydrating / unknown、App context待ち）。queueにも送らず、
          // draftを保持したまま返す。App contextの親callbackによる
          // 拒否だけでは session不一致等を防げないため、composer側で止める。
          return;
        } else {
          enqueue();
          return;
        }
      }
      const submission = resolveChatCommandSubmission(
        value,
        activeCommand,
        attachedFiles.length > 0,
      );
      if (submission.error) {
        toast.error(submission.error);
        return;
      }
      if (
        submission.capabilities.includes("work_intake") &&
        attachedFiles.length > 0 &&
        !projectId
      ) {
        toast.error(
          "/inbox の添付は保存先プロジェクトを選択してから送信してください",
        );
        return;
      }
      const emptySubmissionAllowed =
        activeCommand?.capability === "work_intake" ||
        activeCommand?.capability === "aoitalk_help";
      if ((isEmpty && !emptySubmissionAllowed) || (disabled && !isSteeringMode)) return;
      if (intentConfirmationEnabled && value.trim() && !/^\/masking(?:\s|$)/i.test(value.trim())) {
        openIntent();
        return;
      }
      const args = [
        submission.content,
        attachedFiles.length > 0 ? attachedFiles : undefined,
        mentions.length > 0 ? mentions : undefined,
        generationProfile,
        submission.capabilities,
        resolveChatToolsRequired(submission.capabilities, toolFreeMode),
      ] as const;
      const submittedDraft: ChatComposerDraft = {
        content: value,
        mentions: [...mentions],
        activeCommand,
        toolFreeMode,
        clientMessageId: composerDraft.clientMessageId,
        dispatchMode: composerDraft.dispatchMode,
      };
      if (appContext) {
        invokeSend(submittedDraft, true, ...args, appContext);
      } else {
        invokeSend(submittedDraft, true, ...args);
      }
    },
    [
      value,
      intentConfirmationEnabled,
      openIntent,
      isEmpty,
      disabled,
      isSteeringMode,
      busy,
      busySubmitBehavior,
      invokeSend,
      onSteer,
      attachedFiles,
      composerDraft.clientMessageId,
      composerDraft.dispatchMode,
      mentions,
      generationProfile,
      activeCommand,
      projectId,
      enqueue,
      toolFreeMode,
      appContext,
      setValue,
    ],
  );

  const handleQuickPromptSend = useCallback(
    (rawContent: string) => {
      const content = rawContent.trim();
      if (!content || disabled || isSteeringMode || intentSubmissionRef.current) return;

      const submission = resolveChatCommandSubmission(content, null, false);
      if (submission.error) {
        toast.error(submission.error);
        return;
      }

      const args = [
        submission.content,
        undefined,
        undefined,
        generationProfile,
        submission.capabilities,
        resolveChatToolsRequired(submission.capabilities, false),
      ] as const;
      if (appContext) {
        invokeSend(undefined, false, ...args, appContext);
      } else {
        invokeSend(undefined, false, ...args);
      }

      requestAnimationFrame(() => textareaRef.current?.focus());
    },
    [
      appContext,
      disabled,
      generationProfile,
      invokeSend,
      isSteeringMode,
    ],
  );

  const editQueuedMessage = useCallback(
    (item: QueuedChatMessage) => {
      setValue((cur) =>
        cur.trim()
          ? `${cur.replace(/\s+$/, "")}\n${item.content}`
          : item.content,
      );
      setMentions((prev) => [...prev, ...item.mentions]);
      onAttachedFilesChange((current) =>
        appendQueuedAttachments(current, item.attachedFiles),
      );
      onAppContextChange?.(item.appContext);
      setMessageQueue((prev) => prev.filter((q) => q.id !== item.id));
      requestAnimationFrame(() => {
        const textarea = textareaRef.current;
        if (!textarea) return;
        textarea.focus();
        textarea.style.height = "auto";
        const lineHeight = 24;
        const maxHeight = lineHeight * 5;
        textarea.style.height = `${Math.min(textarea.scrollHeight, maxHeight)}px`;
      });
    },
    [onAppContextChange, onAttachedFilesChange, setMentions, setValue],
  );

  const removeQueuedMessage = useCallback((id: string) => {
    setMessageQueue((prev) => prev.filter((q) => q.id !== id));
  }, []);

  const applyChatCommand = useCallback(
    (command: ChatCommandDefinition) => {
      setShowSlashMenu(false);
      setSlashSelectionIndex(0);

      // Literal commands remain in the submitted message.  In particular,
      // /masking must reach the server parser as the same raw token whether
      // the user picked it from the menu or typed it directly; it is not an
      // active LLM capability and must never be routed through one.
      if (command.kind === "literal") {
        setValue(`${command.command} `);
        setActiveCommand(null);
        requestAnimationFrame(() => textareaRef.current?.focus());
        return;
      }

      setValue("");

      if (command.kind === "toggle") {
        if (command.target === "project_context") {
          const nextValue = !projectContextEnabled;
          onProjectContextToggle?.(nextValue);
          toast.success(`Project context: ${nextValue ? "on" : "off"}`);
        } else {
          const nextValue = !deepResearchEnabled;
          if (nextValue && toolFreeMode) {
            toast.error("Deep Research を使うには無料モデルのみを解除してください");
            return;
          }
          setDeepResearchMode(nextValue);
          toast.success(`Deep Research: ${nextValue ? "on" : "off"}`);
        }
        requestAnimationFrame(() => textareaRef.current?.focus());
        return;
      }

      setActiveCommand(command);
      toast.success(`${command.label} を次の送信に適用します`);
      requestAnimationFrame(() => textareaRef.current?.focus());
    },
    [
      deepResearchEnabled,
      onProjectContextToggle,
      projectContextEnabled,
      setDeepResearchMode,
      setActiveCommand,
      toolFreeMode,
      setValue,
    ],
  );

  const applySkillCommand = useCallback(
    (command: SkillSlashCommand) => {
      setValue(`${command.command} `);
      setShowSlashMenu(false);
      setSlashSelectionIndex(0);
      requestAnimationFrame(() => textareaRef.current?.focus());
    },
    [setValue],
  );

  const handleProjectContextMenuToggle = useCallback(
    (checked: boolean) => {
      onProjectContextToggle?.(checked);
      requestAnimationFrame(() => textareaRef.current?.focus());
    },
    [onProjectContextToggle],
  );

  const handleDeepResearchMenuToggle = useCallback(
    (checked: boolean) => {
      if (checked && toolFreeMode) {
        toast.error("Deep Research を使うには無料モデルのみを解除してください");
        return;
      }
      setDeepResearchMode(checked);
      requestAnimationFrame(() => textareaRef.current?.focus());
    },
    [setDeepResearchMode, toolFreeMode],
  );

  const handleWebSearchMenuToggle = useCallback(
    (checked: boolean) => {
      if (checked) {
        if (!searchCommand) {
          toast.error("Web検索コマンドが見つかりません");
          return;
        }
        setActiveCommand(searchCommand);
        toast.success("Web検索を次の送信に適用します");
      } else if (webSearchActive) {
        setActiveCommand(null);
        toast.success("Web検索を解除しました");
      }
      requestAnimationFrame(() => textareaRef.current?.focus());
    },
    [searchCommand, webSearchActive, setActiveCommand],
  );

  const handleToolsMenuOpenChange = useCallback((open: boolean) => {
    setToolsMenuOpen(open);
    if (!open) {
      // App contextなど、閉じた直後に別のpopoverを開く場合はtextareaへ戻さない
      if (skipToolsMenuRefocusRef.current) {
        skipToolsMenuRefocusRef.current = false;
        return;
      }
      requestAnimationFrame(() => textareaRef.current?.focus());
    }
  }, []);

  const applySlashMenuItem = useCallback(
    (item: SlashMenuItem) => {
      if (item.kind === "chat") {
        applyChatCommand(item.command);
        return;
      }
      applySkillCommand(item.command);
    },
    [applyChatCommand, applySkillCommand],
  );

  const firstMatchingSkillCommand = useCallback(
    (token: string): SkillSlashCommand | null => {
      const normalized = token.trim().toLowerCase();
      if (!normalized || normalized === "/") return null;
      return (
        skillCommands.find((item) =>
          item.command.toLowerCase().startsWith(normalized),
        ) ?? null
      );
    },
    [skillCommands],
  );

  const completeSlashCommandPrefix = useCallback(() => {
    const token = value.trim();
    if (!showSlashMenu || !isSlashCommandToken(token)) return false;
    if (findChatCommand(token)) return false;
    if (
      skillCommands.some(
        (item) => item.command.toLowerCase() === token.toLowerCase(),
      )
    ) {
      return false;
    }

    const completion =
      completeChatCommandPrefix(token) ??
      firstMatchingSkillCommand(token)?.command ??
      null;
    if (!completion || completion.toLowerCase() === token.toLowerCase()) {
      return false;
    }

    setValue(completion);
    setShowSlashMenu(true);
    requestAnimationFrame(() => {
      const textarea = textareaRef.current;
      if (!textarea) return;
      textarea.focus();
      textarea.setSelectionRange(completion.length, completion.length);
    });
    return true;
  }, [
    firstMatchingSkillCommand,
    setValue,
    showSlashMenu,
    skillCommands,
    value,
  ]);

  const confirmSlashCommand = useCallback(() => {
    if (showSlashMenu && selectedSlashMenuIndex >= 0) {
      const selectedItem = slashMenuItems[selectedSlashMenuIndex];
      if (selectedItem) {
        applySlashMenuItem(selectedItem);
        return true;
      }
    }

    const token = value.trim();
    if (!isSlashCommandToken(token)) return false;

    const exactChatCommand = findChatCommand(token);
    if (exactChatCommand) {
      applyChatCommand(exactChatCommand);
      return true;
    }

    const exactSkillCommand = skillCommands.find(
      (item) => item.command.toLowerCase() === token.toLowerCase(),
    );
    if (exactSkillCommand) {
      applySkillCommand(exactSkillCommand);
      return true;
    }

    const firstChatCommand = firstMatchingChatCommand(token);
    if (firstChatCommand) {
      applyChatCommand(firstChatCommand);
      return true;
    }

    const firstSkillCommand = firstMatchingSkillCommand(token);
    if (firstSkillCommand) {
      applySkillCommand(firstSkillCommand);
      return true;
    }

    return false;
  }, [
    applyChatCommand,
    applySkillCommand,
    applySlashMenuItem,
    firstMatchingSkillCommand,
    selectedSlashMenuIndex,
    showSlashMenu,
    skillCommands,
    slashMenuItems,
    value,
  ]);

  const moveSlashSelection = useCallback(
    (direction: 1 | -1) => {
      if (slashMenuItems.length === 0) return;
      setSlashSelectionIndex((prev) => {
        const current = Math.min(prev, slashMenuItems.length - 1);
        return (
          (current + direction + slashMenuItems.length) % slashMenuItems.length
        );
      });
    },
    [slashMenuItems.length],
  );

  const handleKeyDown = (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.nativeEvent.isComposing || e.keyCode === 229) return;

    if (showSlashMenu && (e.key === "ArrowDown" || e.key === "ArrowUp")) {
      if (slashMenuItems.length > 0) {
        e.preventDefault();
        e.stopPropagation();
        moveSlashSelection(e.key === "ArrowDown" ? 1 : -1);
      }
      return;
    }

    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      // A directly typed bare `/help` is a complete one-turn request, not a
      // request to arm a persistent command chip.  The slash menu remains
      // available for users who intentionally select Help and then type a
      // question (or submit the empty chip with the send button).
      if (value.trim().toLowerCase() === "/help") {
        setShowSlashMenu(false);
        setSlashSelectionIndex(0);
        // Help is a complete command turn.  Even while another generation is
        // running, route it through the normal send path (personal: queue,
        // shared: immediate) instead of sending a steer payload that would
        // lose the reserved capability metadata.
        handleSend();
        return;
      }
      if (confirmSlashCommand()) return;
      if (!showSlashMenu && !showMentionMenu) {
        handleSend({
          steerImmediately: resolveComposerBusyEnterAction(e) === "steer",
        });
      }
    }
    if (
      e.key === "Tab" ||
      (e.key === "ArrowRight" &&
        e.currentTarget.selectionStart === e.currentTarget.value.length &&
        e.currentTarget.selectionEnd === e.currentTarget.value.length)
    ) {
      if (completeSlashCommandPrefix()) {
        e.preventDefault();
        return;
      }
    }
    if (e.key === "Escape") {
      if (showSlashMenu) {
        setShowSlashMenu(false);
        setSlashSelectionIndex(0);
      }
      if (showMentionMenu) setShowMentionMenu(false);
    }
  };

  const loadSkillCommands = useCallback(() => {
    if (skillsFetchedRef.current) return;
    skillsFetchedRef.current = true;
    fetchSkillSlashCommands(projectId)
      .then(setSkillCommands)
      .catch((err) => {
        console.warn("スキル一覧の取得に失敗:", err);
        skillsFetchedRef.current = false;
      });
  }, [projectId]);

  const handleSlashSearchChange = useCallback(
    (nextValue: string) => {
      const compact = nextValue.replace(/\s+/g, "");
      const commandToken = compact.startsWith("/") ? compact : `/${compact}`;
      setValue(commandToken || "/");
      setShowSlashMenu(true);
      setSlashSelectionIndex(0);
      loadSkillCommands();
    },
    [loadSkillCommands, setValue],
  );

  const handleChange = (
    newValue: string,
    cursorPos: number,
    isCodeBlock: boolean,
  ) => {
    setValue(newValue);

    if (isCodeBlock) {
      setShowSlashMenu(false);
      setSlashSelectionIndex(0);
      setShowMentionMenu(false);
      setMentionQuery("");
      dismissSnippetAutocomplete();
      return;
    }

    // スラッシュコマンド検出
    if (newValue.startsWith("/") && !/\s/.test(newValue)) {
      setShowSlashMenu(true);
      setSlashSelectionIndex(0);
      loadSkillCommands();
    } else if (!newValue.startsWith("/") || newValue.includes(" ")) {
      setShowSlashMenu(false);
      setSlashSelectionIndex(0);
    }

    // @メンション検出
    const textBeforeCursor = newValue.slice(0, cursorPos);
    const atMatch = textBeforeCursor.match(/@([^\s@]*)$/);
    if (atMatch && !/^\/masking(?:\s|$)/i.test(newValue.trimStart())) {
      setShowMentionMenu(true);
      setMentionQuery(atMatch[1]);
    } else {
      setShowMentionMenu(false);
      setMentionQuery("");
    }
  };

  const handleMentionSelect = useCallback(
    (item: MentionItem) => {
      const cursorPos = textareaRef.current?.selectionStart || 0;
      const textBeforeCursor = value.slice(0, cursorPos);
      const atIndex = textBeforeCursor.lastIndexOf("@");

      // Docsは既存のサーバー検証済みcanonical参照を使う。これにより
      // WebSocket/RESTのどちらでも、タイトル検索へ戻らず正確なnodeを解決できる。
      const mentionToken =
        item.type === "docs"
          ? createDocsNodeWikilink(item.id, item.name)
          : `@[[${item.type}:${item.id}:${item.name}]]`;
      const newValue =
        value.slice(0, atIndex) + mentionToken + " " + value.slice(cursorPos);
      setValue(newValue);
      if (item.type !== "docs") {
        setMentions((prev) => [...prev, item]);
      }
      setShowMentionMenu(false);
      setMentionQuery("");
      textareaRef.current?.focus();
    },
    [setMentions, setValue, value],
  );

  // File selection, paste and drop all pass through this budget boundary.
  const addFiles = useCallback(
    (files: FileList | File[]) => {
      const incoming = Array.from(files);
      onAttachedFilesChange((prev) => {
        const accepted = [...prev];
        for (const file of incoming) {
          const error = chatAttachmentError([...accepted, file]);
          if (error) toast.error(`${file.name}: ${error}`);
          else accepted.push(file);
        }
        return accepted.length > prev.length ? accepted : prev;
      });
    }, [onAttachedFilesChange],
  );

  // ファイル削除
  const removeFile = useCallback(
    (index: number) => {
      onAttachedFilesChange((prev) => prev.filter((_, i) => i !== index));
    },
    [onAttachedFilesChange],
  );

  // ドラッグ&ドロップハンドラ
  const handleDragOver = useCallback((e: React.DragEvent) => {
    e.preventDefault();
    e.stopPropagation();
    setIsDragOver(true);
  }, []);

  const handleDragLeave = useCallback((e: React.DragEvent) => {
    e.preventDefault();
    e.stopPropagation();
    setIsDragOver(false);
  }, []);

  const handleDrop = useCallback(
    (e: React.DragEvent) => {
      e.preventDefault();
      e.stopPropagation();
      setIsDragOver(false);
      if (e.dataTransfer.files && e.dataTransfer.files.length > 0) {
        addFiles(e.dataTransfer.files);
      }
    },
    [addFiles],
  );

  // Clipboard file items share the picker/drop validation for every format.
  const handlePaste = useCallback(
    (event: React.ClipboardEvent<HTMLTextAreaElement>) => {
      const items = event.clipboardData?.items;
      if (!items) return;

      const pastedFiles = Array.from(items)
        .filter(
          (item) => item.kind === "file",
        )
        .map((item) => item.getAsFile())
        .filter((file): file is File => file !== null);

      if (pastedFiles.length === 0) return;

      event.preventDefault();
      addFiles(pastedFiles);
    },
    [addFiles],
  );

  // ファイル選択ハンドラ
  const handleFileSelect = useCallback(
    (e: React.ChangeEvent<HTMLInputElement>) => {
      if (e.target.files && e.target.files.length > 0) {
        addFiles(e.target.files);
        // inputをリセットして同じファイルを再選択可能に
        e.target.value = "";
      }
    },
    [addFiles],
  );

  const handleVoiceTranscript = useCallback(
    async (text: string) => {
      const result = await onSend(text);
      return result === "retained" ? "accepted" : result;
    },
    [onSend],
  );

  return (
    <div
      ref={composerRootRef}
      className="shrink-0 bg-background px-4 py-2"
      data-chat-composer="true"
    >
      <ChatIntentDialog intent={intent} onClosed={() => textareaRef.current?.focus()} />
      <div className={CHAT_COMPOSER_COLUMN}>
        {/* 添付ファイルプレビュー */}
        {attachedFiles.length > 0 && (
          <div className="flex max-h-40 flex-wrap gap-2 overflow-y-auto">
            {attachedFiles.map((file, index) => (
              <ComposerAttachmentPreview
                key={`${file.name}-${index}`}
                file={file}
                onRemove={() => removeFile(index)}
              />
            ))}
            <div className="flex w-full flex-wrap items-center gap-2 text-xs text-muted-foreground">
              <span>{attachedFiles.length}/12件 · 合計{formatBytes(attachedFiles.reduce((size, file) => size + file.size, 0))}/100 MB</span>
              <Button type="button" size="xs" variant="outline" onClick={() => setValue(value.trim()
                ? `${value}\nこれらの添付を手がかりに、Docs・Knowledge・会話・資料から探してください。`
                : "これらの添付を手がかりに、Docs・Knowledge・会話・資料から探してください。")}>添付で探す</Button>
              <Button type="button" size="xs" variant="ghost" onClick={() => setValue(value.trim()
                ? `${value}\n各添付を個別の手がかりにして検索してください。`
                : "各添付を個別の手がかりにして検索してください。")}>個別に探す</Button>
            </div>
          </div>
        )}

        {messageQueue.length > 0 && (
          <div className="overflow-hidden rounded-md border border-border-subtle bg-surface-container-low text-xs shadow-none">
            <div className="flex min-h-9 items-center gap-2 border-b border-border-subtle px-3 py-2 font-medium text-text-secondary">
              <CornerDownRight className="size-3.5 shrink-0" />
              <span>送信待ち {messageQueue.length}件</span>
            </div>
            <div className="max-h-32 space-y-1 overflow-y-auto px-3 py-2">
              {messageQueue.map((item) => (
                <div
                  key={item.id}
                  className="grid grid-cols-[minmax(0,1fr)_auto_auto] items-center gap-2"
                >
                  <span
                    className="min-w-0 truncate text-foreground/85"
                    title={item.content}
                  >
                    {item.content}
                  </span>
                  <button
                    type="button"
                    onClick={() => editQueuedMessage(item)}
                    className="flex size-6 shrink-0 items-center justify-center rounded-md text-muted-foreground transition-colors hover:bg-background/70 hover:text-foreground"
                    aria-label="この送信待ちを編集"
                    title="編集"
                  >
                    <Pencil className="size-3.5" />
                  </button>
                  <button
                    type="button"
                    onClick={() => removeQueuedMessage(item.id)}
                    className="flex size-6 shrink-0 items-center justify-center rounded-md text-muted-foreground transition-colors hover:bg-destructive hover:text-destructive-foreground"
                    aria-label="この送信待ちを削除"
                    title="削除"
                  >
                    <X className="size-3.5" />
                  </button>
                </div>
              ))}
            </div>
          </div>
        )}

        <div data-chat-composer-shell className={CHAT_COMPOSER_FRAME}>
          <div className="relative min-w-0 w-full px-1 pt-1">
            {((!isSteeringMode && (Boolean(activeCommand) || toolsMenuActive)) || intentConfirmationEnabled) && (
              <div
                className="mb-1 flex min-w-0 flex-wrap items-center gap-1.5"
                data-testid="chat-composer-active-chips"
              >
                {!isSteeringMode && activeCommand && (
                  <span className="inline-flex max-w-full items-center gap-1.5 rounded-md border border-primary/35 bg-primary-container px-2 py-1 text-xs font-medium text-on-primary-container">
                    <span className="truncate">{activeCommand.label}</span>
                    <button
                      type="button"
                      className="rounded-sm text-on-primary-container/80 hover:text-on-primary-container focus-visible:outline-2 focus-visible:outline-ring"
                      onClick={() => setActiveCommand(null)}
                      aria-label={`${activeCommand.label} commandを解除`}
                      title={`${activeCommand.label} commandを解除`}
                    >
                      <X className="size-3" />
                    </button>
                  </span>
                )}

                {intentConfirmationEnabled && (
                  <span className="inline-flex max-w-full items-center gap-1.5 rounded-md border border-primary/35 bg-primary-container px-2 py-1 text-xs font-medium text-on-primary-container">
                    <span className="truncate">意図確認</span>
                    <button
                      type="button"
                      className="rounded-sm text-on-primary-container/80 hover:text-on-primary-container focus-visible:outline-2 focus-visible:outline-ring"
                      onClick={() => setIntentConfirmationEnabled(false)}
                      disabled={intent.sending}
                      aria-label="意図確認を解除"
                      title="意図確認を解除"
                    >
                      <X className="size-3" />
                    </button>
                  </span>
                )}

                {!isSteeringMode && projectContextEnabled && (
                  <span className="inline-flex max-w-full items-center gap-1.5 rounded-md border border-primary/35 bg-primary-container px-2 py-1 text-xs font-medium text-on-primary-container">
                    <span className="truncate">Project context</span>
                    <button
                      type="button"
                      className="rounded-sm text-on-primary-container/80 hover:text-on-primary-container focus-visible:outline-2 focus-visible:outline-ring"
                      onClick={() => handleProjectContextMenuToggle(false)}
                      aria-label="Project contextを解除"
                      title="Project contextを解除"
                    >
                      <X className="size-3" />
                    </button>
                  </span>
                )}

                {!isSteeringMode && deepResearchEnabled && (
                  <span className="inline-flex max-w-full items-center gap-1.5 rounded-md border border-primary/35 bg-primary-container px-2 py-1 text-xs font-medium text-on-primary-container">
                    <span className="truncate">Deep Research</span>
                    <button
                      type="button"
                      className="rounded-sm text-on-primary-container/80 hover:text-on-primary-container focus-visible:outline-2 focus-visible:outline-ring"
                      onClick={() => handleDeepResearchMenuToggle(false)}
                      aria-label="Deep Researchを解除"
                      title="Deep Researchを解除"
                    >
                      <X className="size-3" />
                    </button>
                  </span>
                )}

                {!isSteeringMode && toolFreeMode && (
                  <span title={freeModelsTooltip} className="inline-flex max-w-full items-center gap-1.5 rounded-md border border-primary/35 bg-primary-container px-2 py-1 text-xs font-medium text-on-primary-container">
                    <span className="truncate">無料モデルのみ</span>
                    <button
                      type="button"
                      className="rounded-sm text-on-primary-container/80 hover:text-on-primary-container focus-visible:outline-2 focus-visible:outline-ring"
                      onClick={() => setToolFreeMode(false)}
                      aria-label="無料モデルのみを解除"
                      title="無料モデルのみを解除"
                    >
                      <X className="size-3" />
                    </button>
                  </span>
                )}

                {!isSteeringMode && appContext && (
                  <span className="inline-flex max-w-full items-center gap-1.5 rounded-md border border-primary/35 bg-primary-container px-2 py-1 text-xs font-medium text-on-primary-container">
                    <span className="truncate">
                      App: {appContext.appName} / {appContext.targetKey}
                    </span>
                    <button
                      type="button"
                      className="rounded-sm text-on-primary-container/80 hover:text-on-primary-container focus-visible:outline-2 focus-visible:outline-ring"
                      onClick={() => onAppContextChange?.(null)}
                      aria-label="App contextを解除"
                      title="App contextを解除"
                    >
                      <X className="size-3" />
                    </button>
                  </span>
                )}
              </div>
            )}

            {/* スラッシュコマンドメニュー */}
            {showSlashMenu && (
              <div
                ref={slashMenuRef}
                className="absolute bottom-full left-0 z-50 mb-2 w-[min(16rem,100%)] rounded-lg border bg-popover shadow-md"
              >
                <Command shouldFilter={false}>
                  <CommandInput
                    value={slashQuery}
                    onValueChange={handleSlashSearchChange}
                    placeholder="コマンド検索..."
                    className="h-8"
                  />
                  <CommandList>
                    <CommandEmpty>コマンドが見つかりません</CommandEmpty>
                    {filteredChatCommands.length > 0 && (
                      <CommandGroup heading="コマンド">
                        {filteredChatCommands.map((cmd, index) => (
                          <CommandItem
                            key={cmd.command}
                            value={`${cmd.command} ${cmd.label}`}
                            data-slash-command-index={index}
                            className={cn(
                              index === selectedSlashMenuIndex &&
                                "bg-muted text-foreground",
                            )}
                            onMouseEnter={() => setSlashSelectionIndex(index)}
                            onSelect={() =>
                              applySlashMenuItem({
                                kind: "chat",
                                command: cmd,
                              })
                            }
                          >
                            <div className="flex flex-col">
                              <span className="font-mono text-sm">
                                {cmd.command}
                              </span>
                              {(cmd.kind === "literal" ||
                                (cmd.kind === "capability" &&
                                  cmd.capability === "aoitalk_help")) && (
                                <span className="text-sm font-medium text-foreground">
                                  {cmd.label}
                                </span>
                              )}
                              <span className="text-xs text-muted-foreground">
                                {cmd.description}
                              </span>
                            </div>
                          </CommandItem>
                        ))}
                      </CommandGroup>
                    )}
                    {filteredSkillCommands.length > 0 && (
                      <CommandGroup heading="スキル（プロンプト）">
                        {filteredSkillCommands.map((cmd, index) => {
                          const menuIndex = filteredChatCommands.length + index;
                          return (
                            <CommandItem
                              key={cmd.command}
                              value={cmd.command}
                              data-slash-command-index={menuIndex}
                              className={cn(
                                menuIndex === selectedSlashMenuIndex &&
                                  "bg-muted text-foreground",
                              )}
                              onMouseEnter={() =>
                                setSlashSelectionIndex(menuIndex)
                              }
                              onSelect={() =>
                                applySlashMenuItem({
                                  kind: "skill",
                                  command: cmd,
                                })
                              }
                            >
                              <div className="flex flex-col">
                                <span className="font-mono text-sm">
                                  {cmd.usage}
                                </span>
                                <span className="text-xs text-muted-foreground">
                                  {cmd.description}
                                </span>
                              </div>
                            </CommandItem>
                          );
                        })}
                      </CommandGroup>
                    )}
                  </CommandList>
                </Command>
              </div>
            )}

            {/* @メンションメニュー */}
            {showMentionMenu && (
              <div className="absolute bottom-full left-0 z-50 mb-2 w-[min(20rem,100%)]">
                <MentionMenu
                  query={mentionQuery}
                  onSelect={handleMentionSelect}
                  onClose={() => setShowMentionMenu(false)}
                  projectId={projectId}
                  sessionId={sessionId}
                />
              </div>
            )}

            <ChatComposerInput
              embedded
              value={value}
              placeholder={
                isSteeringMode
                  ? "メッセージを入力（Enter: 次に送る / Ctrl+Enter: 今の応答へ割り込む）"
                  : composerPlaceholder
              }
              placeholderVariants={
                isSteeringMode
                  ? [
                      "メッセージを入力（Enter: 送信 / Ctrl+Enter: 割り込み）",
                      "メッセージを入力",
                    ]
                  : !activeCommand && !deepResearchEnabled
                    ? ["メッセージを入力... (/ コマンド、@ メンション)", "メッセージを入力..."]
                    : undefined
              }
              onValueChange={handleChange}
              onKeyDown={handleKeyDown}
              onPaste={handlePaste}
              onInputRef={setComposerInputRef}
              onCursorContextChange={handleComposerCursorContextChange}
              onDragOver={handleDragOver}
              onDragLeave={handleDragLeave}
              onDrop={handleDrop}
              isDragOver={isDragOver}
            />
          </div>
          <div data-chat-composer-toolbar className="grid grid-cols-[minmax(0,1fr)_auto] items-end gap-x-2 gap-y-1 border-t border-border/70 px-2 py-1.5">
            <div className="flex min-w-0 flex-wrap items-center gap-1">
              <GenerationProfileSelector
                value={generationProfile}
                onChange={handleGenerationProfileChange}
                open={generationProfileMenuOpen}
                onOpenChange={setGenerationProfileMenuOpen}
                onComposerFocusRequest={() => textareaRef.current?.focus()}
              />
              <PlanningPolicySelector
                value={
                  planningPolicyHydrated
                    ? localPlanningPolicy
                    : DEFAULT_PLANNING_POLICY
                }
                onChange={handlePlanningPolicyChange}
                open={planningPolicyMenuOpen}
                onOpenChange={setPlanningPolicyMenuOpen}
                onComposerFocusRequest={() => textareaRef.current?.focus()}
              />

          <DropdownMenu
            open={toolsMenuOpen}
            onOpenChange={handleToolsMenuOpenChange}
          >
            <DropdownMenuTrigger
              render={
                <Button
                  ref={toolsMenuButtonRef}
                  type="button"
                  variant={toolsMenuActive ? "secondary" : "ghost"}
                  size="icon"
                  className={cn(
                    "shrink-0",
                    toolsMenuActive &&
                      "border border-primary/40 text-primary shadow-sm",
                  )}
                  disabled={disabled || isSteeringMode}
                  title="ツール (Ctrl+.)"
                  aria-label="ツール"
                  aria-pressed={toolsMenuActive}
                />
              }
            >
              <Plus className="size-4" />
            </DropdownMenuTrigger>
            <DropdownMenuContent
              side="top"
              sideOffset={8}
              align="start"
              className="w-56"
            >
                  <DropdownMenuCheckboxItem
                    mnemonic="I"
                    checked={intentConfirmationEnabled}
                    disabled={intent.sending}
                    onCheckedChange={(checked) => setIntentConfirmationEnabled(checked === true)}
                    className="gap-2 py-1.5"
                  >
                    <Brain className="size-4" />
                    <span>意図確認</span>
                  </DropdownMenuCheckboxItem>
                  <DropdownMenuSeparator />
                  <DropdownMenuCheckboxItem
                    mnemonic="P"
                    checked={projectContextEnabled}
                    onCheckedChange={(checked) =>
                      handleProjectContextMenuToggle(checked === true)
                    }
                    className="gap-2 py-1.5"
                  >
                    <FolderOpen className="size-4" />
                    <span>Project context</span>
                  </DropdownMenuCheckboxItem>
                  <DropdownMenuCheckboxItem
                    mnemonic="D"
                    checked={deepResearchEnabled}
                    onCheckedChange={(checked) =>
                      handleDeepResearchMenuToggle(checked === true)
                    }
                    className="gap-2 py-1.5"
                  >
                    <Brain className="size-4" />
                    <span>Deep Research</span>
                  </DropdownMenuCheckboxItem>
                  <DropdownMenuCheckboxItem
                    mnemonic="W"
                    checked={webSearchActive}
                    onCheckedChange={(checked) =>
                      handleWebSearchMenuToggle(checked === true)
                    }
                    className="gap-2 py-1.5"
                  >
                    <Search className="size-4" />
                    <span>Web検索</span>
                  </DropdownMenuCheckboxItem>
                  <DropdownMenuCheckboxItem
                    mnemonic="N"
                    checked={toolFreeMode}
                    disabled={deepResearchEnabled}
                    onCheckedChange={(checked) => setToolFreeMode(checked === true)}
                    className="gap-2 py-1.5"
                  >
                    <Gauge className="size-4" />
                    <span>無料モデルのみ</span>
                  </DropdownMenuCheckboxItem>
                  <DropdownMenuSeparator />
                  <DropdownMenuItem
                    mnemonic="A"
                    onClick={() => {
                      skipToolsMenuRefocusRef.current = true;
                      requestAnimationFrame(() => setAppContextPickerOpen(true));
                    }}
                    className="gap-2 py-1.5"
                  >
                    <AppWindow className="size-4" />
                    <span>
                      App context
                      {appContext
                        ? `: ${appContext.appName} / ${appContext.targetKey}`
                        : "…"}
                    </span>
                  </DropdownMenuItem>
              <DropdownMenuItem
                mnemonic="F"
                onClick={() => fileInputRef.current?.click()}
                className="gap-2 py-1.5"
              >
                <Paperclip className="size-4" />
                <span>ファイル添付</span>
              </DropdownMenuItem>
            </DropdownMenuContent>
          </DropdownMenu>
              <VoicePanel
                conversationSessionId={sessionId}
                projectId={projectId}
                includeProjectContext={projectContextEnabled}
                characterName={runtime?.currentCharacter ?? null}
                ensureConversationSession={ensureLiveVoiceConversationSession}
                assistantMessage={voiceAssistantMessage}
                chatBusy={Boolean(busy)}
                onSendTranscript={handleVoiceTranscript}
                onStopGeneration={onStop}
                disabled={disabled}
              />
              <AppContextPicker
                value={appContext}
                projectId={projectId}
                onChange={onAppContextChange ?? (() => undefined)}
                open={appContextPickerOpen}
                onOpenChange={setAppContextPickerOpen}
                anchorRef={toolsMenuButtonRef}
              />
          <input
            ref={fileInputRef}
            type="file"
            multiple
            className="hidden"
            onChange={handleFileSelect}
          />
          {toolFreeMode && (
            <span tabIndex={0} title={freeModelsTooltip} aria-label={freeModelsTooltip}
              className="inline-flex min-w-0 max-w-56 items-center gap-1.5 truncate rounded-md bg-muted px-2 py-1 text-xs font-medium text-foreground">
              <Gauge className="size-3.5 shrink-0" />
              <span className="truncate">{freeModel?.label ?? (freeModelsStatus === "loading" ? "無料モデル取得中…" : "利用可能な無料モデルなし")}</span>
            </span>
          )}
          <div className={toolFreeMode ? "hidden" : "contents"}>
          {runtime ? (
            <ModelControl
              runtime={runtime}
              userSettings={userSettings}
              llmMode={llmMode}
              llmModeOptions={llmModeOptions}
              llmModeLabels={llmModeLabels}
              llmModeLoading={llmModeLoading}
              llmModeError={llmModeError}
              onLlmModeChange={onLlmModeChange}
              sessionId={sessionId}
              userScopeKey={draftUserId}
              modelPickerOpen={modelPickerOpen}
              onModelPickerOpenChange={setModelPickerOpen}
              finalFocus={composerFinalFocus}
              onLlmModeRefresh={refreshLlmMode}
              agentId={agentId}
            />
          ) : (
            <RuntimeLessModelPicker
              open={modelPickerOpen}
              onOpenChange={setModelPickerOpen}
              finalFocus={composerFinalFocus}
            />
          )}
          </div>

          <ChatQuickPrompts
            sendDisabled={disabled || isSteeringMode}
            onSendPrompt={handleQuickPromptSend}
          />
            </div>
            <div data-chat-composer-primary-actions className="flex shrink-0 items-center gap-1">
          {isSteeringMode ? (
            <>
              <Button
                type="button"
                size="default"
                onMouseDown={(event) => event.preventDefault()}
                onClick={() => handleSend()}
                disabled={
                  !value.trim() && activeCommand?.capability !== "aoitalk_help"
                }
                className="shrink-0"
                title="送信待ちに追加 (Enter)"
                aria-label="送信待ちに追加"
              >
                <Send className="size-4" />
                <span className="hidden @min-[28rem]/composer:inline">送信</span>
              </Button>
              {onStop && (
                <Button
                  type="button"
                  variant="destructive"
                  size="icon"
                  onClick={onStop}
                  className="shrink-0"
                  title="応答生成を停止"
                  aria-label="応答生成を停止"
                >
                  <Square className="size-4" />
                </Button>
              )}
            </>
          ) : (
            <>
              <Button
                size="default"
                onMouseDown={(event) => event.preventDefault()}
                onClick={() => handleSend()}
                disabled={
                  (isEmpty &&
                    activeCommand?.capability !== "work_intake" &&
                    activeCommand?.capability !== "aoitalk_help") ||
                  disabled
                }
                className="shrink-0"
                title="送信"
                aria-label="送信"
              >
                <Send className="size-4" />
                <span className="hidden @min-[28rem]/composer:inline">送信</span>
              </Button>
              {/* F-C is正: shared ("send") mode is not steering mode, but the
                  Stop button must stay visible while generation is active. */}
              {busy && onStop && (
                <Button
                  type="button"
                  variant="destructive"
                  size="icon"
                  onClick={onStop}
                  className="shrink-0"
                  title="応答生成を停止"
                  aria-label="応答生成を停止"
                >
                  <Square className="size-4" />
                </Button>
              )}
            </>
          )}
            </div>
          </div>
        </div>
      </div>
      <SnippetPopup state={snippetState} />
    </div>
  );
}
