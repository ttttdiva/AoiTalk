"use client";

import { ProviderMark } from "@/components/chat/chat-model-picker";


import { AppSelect } from "@/components/ui/app-select";
import { useEffect, useRef, useState, type KeyboardEvent } from "react";

import Link from "next/link";
import {
  Download,
  Loader2,
  RefreshCcw,
  Search,
  Trash2,
} from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle, DialogTrigger } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { HelpPopover } from "@/components/ui/help-popover";
import { Separator } from "@/components/ui/separator";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { UNLOADED_REASON, pickerGroups, providerPickerModels } from "@/lib/model-picker";
import { providerLabel } from "@/lib/provider-labels";
import { modelsUsableFor } from "@/lib/model-purpose";
import { useProviderBilling } from "@/hooks/use-provider-billing";
import { useFreeTeamBillingContext } from "@/hooks/use-free-team-billing-context";
import { SearchableSelect, type SearchableSelectGroup } from "@/components/ui/searchable-select";
import {
  SettingsCheckingPlaceholder,
  SettingsConnectingPanel,
  SettingsInlineNotice,
  SettingsReconnectingNotice,
  useSettingsBackendConnection,
} from "./settings-connection";
import { LlmModelHelp, LlmModelSummary, type LlmModelPageTab } from "./llm-model-summary";
import { formatBytes } from "@/lib/utils";
import { LlmMediaModelTabs } from "./llm-media-model-tabs";
import { LlmProjectAutomationRouting } from "./llm-project-automation-routing";
import { LlmModelGroupsPanel } from "./llm-model-groups-panel";
import { LlmProviderVisibilitySettings } from "./llm-provider-visibility-settings";
import { HiapiCampaignSettings } from "./hiapi-campaign-settings";
import { FreeCloudSettings } from "./free-cloud-settings";
import { isFreeCloudProvider } from "@/lib/free-cloud-providers";
import { OpenRouterProviderRouting } from "./openrouter-provider-routing";
import { FreeTeamSettingsPanel } from "./free-team-settings-panel";
import { onFreeTeamDialogRequest } from "./free-team-dialog-request";
import { LlmExternalPrivacySettings } from "./llm-external-privacy-settings";
import { LlmCloudAdvisorSettings } from "./llm-cloud-advisor-settings";
import { DecisionModelSettingsSection } from "./decision-model-settings-section";
import { LlmModelRoles } from "./llm-model-roles";
import { LlamaCppRuntimePanel } from "./llama-cpp-runtime-panel";
import { StrataRuntimePanel } from "./strata-runtime-panel";
import { ManagedLocalRuntimePanel } from "./managed-local-runtime-panel";
import { EmbeddingRuntimePanel } from "./embedding-runtime-panel";
import { useLlmModelSection } from "./llm-model-section-state";
import { useRouter } from "next/navigation";
import { agentCompositionHref } from "./agent-map/agent-map-links";
import {
  hasDeploymentMetadata,
  resolveEffectiveModelId,
  resolveEffectiveProviderId,
} from "@/lib/llm-provider-visibility";
import {
  modelSourceLabel,
  modelSummary,
  providerHint,
  providerSourceLabel,
  type LlmModelCatalogResponse,
  llamaCppRuntimeProfileForModel,
  managedLocalRuntimeForSelection, localRuntimePrepared,
  shouldShowLlamaCppRuntimePanel,
} from "./llm-model-section-types";

const CUSTOM_MODEL_OPTION = "__custom__";
/** Local speech recognition engines by their display names. */
const speechEngineName = (engine: string) => ({ whisper: "Whisper", "faster-whisper": "faster-whisper", faster_whisper: "faster-whisper", kotoba: "Kotoba-Whisper", reazonspeech: "ReazonSpeech" } as Record<string, string>)[engine] ?? engine;
const EMPTY_CATALOG: LlmModelCatalogResponse = { current: { provider: "", model: "" }, providers: [] };

type LlmSettingsSection = LlmModelPageTab | "cloud";

/**
 * The tab is kept in the address, one history entry per tab like the settings categories, so
 * 戻る returns to the previous tab and a link (or a reload) opens the same tab.
 */
function rememberTab(section: LlmModelPageTab | "cloud") {
  if (typeof window === "undefined" || section === "cloud") return;
  const url = new URL(window.location.href);
  if (section === "roles") url.searchParams.delete("tab");
  else url.searchParams.set("tab", section);
  if (url.href === window.location.href) return;
  window.history.pushState(window.history.state, "", url);
}

/** 設定 › 言語モデル: the dedicated page (/settings/llm-model). */
export function LlmModelSection({ isAdmin = true, initialSection = "roles" }: { isAdmin?: boolean; initialSection?: LlmSettingsSection } = {}) {
  const router = useRouter();
  const connection = useSettingsBackendConnection();
  const [requestedSection, setActiveSection] = useState<LlmSettingsSection>(initialSection);
  // Free Team is only for administrators; anyone else sees モデル.
  const activeSection: LlmSettingsSection = !isAdmin && requestedSection === "free-team" ? "roles" : requestedSection;
  const modelSection = useLlmModelSection();
  const {
    setExpanded, catalog, provider, model, customModel, customPickedProvider, setCustomPickedProvider, loading, refreshing, saving,
    pulling, pullInput, setPullInput, task, deletingModel, modelSearch, setModelSearch, setModelPage,
    baseUrl, setBaseUrl, apiKey, setApiKey, reasoningEffort, setReasoningEffort,
    llamaCppDraft, setLlamaCppDraft, llamaCppError,
    llamaCppModelRootState, llamaCppModelRootLoading, llamaCppModelRootSaving,
    llamaCppModelRootError, saveLlamaCppModelRoot,
    chatgptWeb,
    externalPrivacy, setExternalPrivacy, imageMode,
    setImageMode, videoMode, setVideoMode, mageVl, setMageVl, modelTab, setModelTab,
    classDrafts, setClassDrafts, savingRouting,
    projectAutomationDraft, setProjectAutomationDraft, projectAutomationProviders,
    selectedProvider, selectedModelId, selectedModel, current, providerOptions,
    visionProvider, audioProvider,
    clipIngestProvider, clipIngestProviders,
    speechEngine, speechModel, audioSource, mediaProviders, filteredModels, totalModelPages,
    currentModelPage, modelPageStart, visibleModels, loadCatalog, handleModelChange,
    handleCustomModelChange, handleProviderChange,
    handleProviderSettingsSave, handleLlamaCppSettingsSave, startPull, percent, hasProviderSettings, showConnectionSettings,
    showReasoningEffort, deleteOllamaModel, saveRoutingSettings, saveExternalPrivacySettings, connectionError,
    localRuntimeStatus, localRuntimeTask, localRuntimeLoading, localRuntimePreparing,
    startLocalRuntimePrepare, cancelLocalRuntimePrepare,
    cloudAdvisor, setCloudAdvisor, cloudAdvisorProviderIds,
    saveCloudAdvisorSettings, catalogError,
  } = modelSection;

  // The 「Free Team 設定」 links (エージェント編成, the モデル tab) open the Free Team tab here.
  useEffect(() => (isAdmin ? onFreeTeamDialogRequest(() => {
    setActiveSection("free-team");
    rememberTab("free-team");
  }) : undefined), [isAdmin]);

  // The tab row scrolls sideways on a phone: keep the selected tab in view (only the row scrolls, not the page),
  // and fade the edge that has more tabs behind it so the row reads as scrollable.
  const tabRowRef = useRef<HTMLDivElement | null>(null);
  const [tabEdges, setTabEdges] = useState({ left: false, right: false });
  const tabRowReady = Boolean(catalog) || catalogError?.kind === "load";
  useEffect(() => {
    const row = tabRowRef.current;
    if (!row) return;
    const update = () => setTabEdges({ left: row.scrollLeft > 2, right: row.scrollLeft + row.clientWidth < row.scrollWidth - 2 });
    const tab = row.querySelector<HTMLElement>(`[data-llm-page-tab="${activeSection}"]`);
    if (tab) {
      const left = tab.offsetLeft - row.offsetLeft;
      const right = left + tab.offsetWidth;
      if (left < row.scrollLeft + 8) row.scrollLeft = Math.max(0, left - 24);
      else if (right > row.scrollLeft + row.clientWidth - 8) row.scrollLeft = right - row.clientWidth + 24;
    }
    update();
    row.addEventListener("scroll", update, { passive: true });
    window.addEventListener("resize", update);
    return () => { row.removeEventListener("scroll", update); window.removeEventListener("resize", update); };
  }, [activeSection, tabRowReady]);

  // 戻る / 進む between tabs: follow the address.
  useEffect(() => {
    const syncTab = () => {
      const tab = new URL(window.location.href).searchParams.get("tab");
      const next: LlmSettingsSection = tab === "base" || tab === "routing" || tab === "privacy" || tab === "free-team" ? tab : "roles";
      setActiveSection(next);
      if (next === "routing") setModelTab((current) => (current === "language" ? "vision" : current));
      else if (next === "base") setModelTab("language");
    };
    window.addEventListener("popstate", syncTab);
    return () => window.removeEventListener("popstate", syncTab);
  }, [setModelTab]);

  // Opened straight on 認識・生成 (?tab=routing): start on its first use.
  useEffect(() => {
    if (initialSection === "routing") setModelTab((tab) => (tab === "language" ? "vision" : tab));
  }, [initialSection, setModelTab]);

  // The page reads its data once the server answers (the old row read it when opened).
  useEffect(() => {
    if (connection === "connected" || connection === "reconnecting") setExpanded(true);
  }, [connection, setExpanded]);

  // 自由入力欄は「カスタム」選択時、または保存済みcustom IDがある場合だけ出す。
  const supportsCustomModel = selectedProvider?.supports_custom_model !== false;
  const customInputVisible = supportsCustomModel
    && (customPickedProvider === provider || customModel.trim() !== "");
  const pickerModelId = customModel.trim() || model;

  const effectiveProvider = resolveEffectiveProviderId(catalog?.deployment);
  const effectiveModel = resolveEffectiveModelId(catalog?.deployment);
  const effectiveLabel = [effectiveProvider, effectiveModel].filter(Boolean).join(" / ");
  const persistedLabel = [current?.provider, current?.model].filter(Boolean).join(" / ");
  // 会話のモデル（main）。固定deploymentでは有効なrouteを示す。
  const mainRouteLabel = effectiveLabel || persistedLabel;
  const deploymentHasMetadata = hasDeploymentMetadata(catalog?.deployment);
  const deploymentIsFixed = catalog?.deployment?.fixed === true && Boolean(effectiveProvider);
  // Child panels use the same filtered provider list as the main selector.  This
  // prevents a deployment-denied provider from resurfacing in media/routing
  // controls while preserving the original catalog metadata for diagnostics.
  const selectionCatalog = catalog
    ? { ...catalog, providers: providerOptions }
    : null;
  const localPrivacyModelOptions = (catalog?.providers ?? [])
    .filter((item) =>
      ["ollama", "sglang", "openai_compatible_local"].includes(item.id)
      && item.available !== false
      && item.disabled !== true,
    )
    .flatMap((item) =>
      (item.models ?? []).map((entry) => ({
        id: entry.id,
        label: entry.label || entry.id,
        provider: item.id,
      })),
    );
  const llamaCppRuntimeSettings = selectedProvider?.settings?.llama_cpp
    ?? selectedProvider?.settings?.runtime_settings
    ?? (selectedProvider?.settings?.runtime_profile
      ? { runtime_profile: selectedProvider.settings.runtime_profile }
      : null)
    ?? null;
  const llamaCppRuntimeProfile = llamaCppRuntimeProfileForModel(
    selectedModel,
    llamaCppRuntimeSettings,
    selectedModelId,
  );
  const showLlamaCppPanel = provider === "openai_compatible_local"
    && shouldShowLlamaCppRuntimePanel(
      selectedModelId,
      selectedModel,
      llamaCppRuntimeSettings,
    );
  const managedLocalRuntime = managedLocalRuntimeForSelection(
    selectedProvider,
    selectedModel,
    selectedModelId,
  );
  const showManagedLocalRuntimePanel = Boolean(managedLocalRuntime);
  const managedLocalRuntimeSettings = managedLocalRuntime === "freetoken"
    ? selectedProvider?.settings?.freetoken
      ?? selectedProvider?.settings?.runtime_settings
      ?? null
    : managedLocalRuntime === "llama_cpp"
      ? selectedProvider?.settings?.runtime_settings
        ?? selectedProvider?.settings?.llama_cpp
        ?? null
      : null;
  const managedLocalRuntimeProfile = selectedModel?.runtime_profile ?? null;
  const sectionItems = [
    { id: "roles" as const, label: "モデル" },
    { id: "base" as const, label: "接続・ローカル" },
    { id: "routing" as const, label: "認識・生成" },
    { id: "privacy" as const, label: "保護・実行環境" },
    // Free Team is the administrators' own setting; it was a dialog too wide for its content.
    ...(isAdmin ? [{ id: "free-team" as const, label: "Free Team" }] : []),
  ];
  // Cloud Advisor is reached from a role's 詳細, not from the tab bar.
  const openDetail = (target: { section: "routing"; tab: "vision" | "audio" | "video" | "clip_ingest" | "clip_ingest_strong" | "project_automation" } | { section: "cloud" } | { section: "base" }) => {
    setActiveSection(target.section);
    rememberTab(target.section);
    setModelTab(target.section === "routing" ? target.tab : "language");
  };

  const openSection = (section: typeof activeSection) => {
    setActiveSection(section);
    rememberTab(section);
    if (section === "base") setModelTab("language");
    if (section === "routing" && modelTab === "language") setModelTab("vision");
  };

  const handleSectionKeyDown = (event: KeyboardEvent<HTMLButtonElement>, section: typeof activeSection) => {
    const currentIndex = sectionItems.findIndex((item) => item.id === section);
    let nextIndex = currentIndex;
    if (event.key === "ArrowRight") nextIndex = (currentIndex + 1) % sectionItems.length;
    else if (event.key === "ArrowLeft") nextIndex = (currentIndex - 1 + sectionItems.length) % sectionItems.length;
    else if (event.key === "Home") nextIndex = 0;
    else if (event.key === "End") nextIndex = sectionItems.length - 1;
    else return;
    event.preventDefault();
    const next = sectionItems[nextIndex].id;
    openSection(next);
    window.requestAnimationFrame(() => document.getElementById(`llm-local-tab-${next}`)?.focus());
  };

  // When only the model list failed, the page keeps its tabs and settings; the list-backed
  // pickers are simply empty and the notice above them offers a reload.
  const shownCatalog: LlmModelCatalogResponse | null = catalog ?? (catalogError?.kind === "load" ? EMPTY_CATALOG : null);
  // Display names from the catalog for the 認識・生成 tiles (「OpenRouter · NVIDIA: Nemotron 3.5 Super VL」).
  const providerName = (id: string | undefined) => providerLabel(id, shownCatalog?.providers);
  const modelName = (providerId: string | undefined, modelId: string | undefined) => {
    if (!modelId) return "";
    const entry = shownCatalog?.providers.find((item) => item.id === providerId);
    return [...(entry?.models ?? []), ...(entry?.chat_models ?? [])].find((item) => item.id === modelId)?.label || modelId;
  };
  // Without the model list the provider still has its name (static table); the model is shown as an id, marked so.
  const routeName = (providerId: string | undefined, modelId: string | undefined) => !catalog ? [providerId ? providerName(providerId) : "", modelId ? `モデル ID ${modelId}` : ""].filter(Boolean).join(" · ") : [providerId ? providerName(providerId) : "", modelId ? modelName(providerId, modelId) : ""].filter(Boolean).join(" · ");
  // 接続・ローカル, 認識・生成 and 保護・実行環境 change shared settings; モデル keeps its own read-only view.
  const readOnly = !isAdmin && activeSection !== "roles";
  const failedProviders = (catalog?.providers ?? []).filter((item) => typeof item.error === "string" && item.error.trim() !== "");
  const { permissions: providerPermissions } = useProviderBilling();
  const billingContext = useFreeTeamBillingContext();
  const providerModels = selectedProvider?.models ?? [];
  const modelGroups: SearchableSelectGroup[] = [
    ...(!customInputVisible && pickerModelId && !providerModels.some((item) => item.id === pickerModelId)
      ? [{ label: "現在の設定", options: [{ value: pickerModelId, label: pickerModelId }] }]
      : []),
    // この選択が保存するのは提供元の既定モデル（/llm/provider-settings の provider + model、課金の印は付かない）。
    // なので無料の経路で送れるモデルだけを選べ、会話に使えないモデル（TTS・画像生成など）は出さない。
    ...pickerGroups(providerPickerModels(selectedProvider ?? { id: provider }, modelsUsableFor(providerModels, "chat"), { permissions: providerPermissions, context: billingContext, note: (item) => modelSourceLabel(item as (typeof providerModels)[number]) })),
    ...(supportsCustomModel ? [{ label: "そのほか", options: [{ value: CUSTOM_MODEL_OPTION, label: "カスタム（モデルIDを入力）" }] }] : []),
  ];

  return (
    <div
      className="mx-auto flex w-full max-w-[1400px] flex-col gap-4 px-4 py-4 md:px-6"
      data-settings-surface="language-models"
      data-llm-model-page
    >
      <header className="flex flex-wrap items-center gap-x-3 gap-y-1.5 border-b border-border pb-3 dark:border-[#333335]">
        <Link
          href="/settings#llm-model"
          aria-label="設定に戻る"
          className="inline-flex items-center rounded-[5px] px-1.5 py-0.5 text-xs text-muted-foreground no-underline hover:bg-muted hover:text-foreground"
        >
          ‹ 設定
        </Link>
        <h1 className="inline-flex shrink-0 items-center gap-1 text-lg font-semibold leading-normal">
          言語モデル
          <HelpPopover label="言語モデルについて"><LlmModelHelp /></HelpPopover>
        </h1>
        <LlmModelSummary catalog={catalog} loading={loading} error={!catalog && catalogError?.kind === "load"} withHelp />
      </header>
      {connection === "reconnecting" && <SettingsReconnectingNotice />}
      {!catalog && connection === "checking" ? (
        <SettingsCheckingPlaceholder />
      ) : !catalog && connection === "connecting" ? (
        <SettingsConnectingPanel />
      ) : (
        <div id="llm-model-content" className="space-y-4">
          {loading ? (
            <div className="flex items-center gap-2 text-sm text-muted-foreground">
              <Loader2 className="size-3 animate-spin" />
              取得中...
            </div>
          ) : shownCatalog ? (
            <>
              {!catalog && (
                <SettingsInlineNotice
                  tone="error"
                  action={{ label: "再読み込み", onClick: () => void loadCatalog(false) }}
                >
                  モデルの一覧を読み込めませんでした。一覧が要る選択は、読み込み直すと使えます。
                </SettingsInlineNotice>
              )}
              <div
                ref={tabRowRef}
                role="tablist"
                aria-label="言語モデル設定"
                data-edge-left={tabEdges.left || undefined}
                data-edge-right={tabEdges.right || undefined}
                style={tabEdges.left || tabEdges.right ? { maskImage: `linear-gradient(to right, ${tabEdges.left ? "transparent, #000 28px" : "#000"}, ${tabEdges.right ? "#000 calc(100% - 28px), transparent" : "#000"})`, WebkitMaskImage: `linear-gradient(to right, ${tabEdges.left ? "transparent, #000 28px" : "#000"}, ${tabEdges.right ? "#000 calc(100% - 28px), transparent" : "#000"})` } : undefined}
                className="relative flex gap-1 overflow-x-auto border-b border-border [scrollbar-width:none] dark:border-[#333335] [&::-webkit-scrollbar]:hidden"
              >
                {sectionItems.map((item) => (
                  <button
                    key={item.id}
                    type="button"
                    role="tab"
                    aria-selected={activeSection === item.id}
                    aria-controls={`llm-local-panel-${item.id}`}
                    id={`llm-local-tab-${item.id}`}
                    tabIndex={activeSection === item.id ? 0 : -1}
                    onClick={() => openSection(item.id)}
                    onKeyDown={(event) => handleSectionKeyDown(event, item.id)}
                    data-llm-page-tab={item.id}
                    className={`-mb-px shrink-0 whitespace-nowrap border-b-2 px-3 py-2 text-sm transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring ${
                      activeSection === item.id
                        ? "border-b-primary font-semibold text-foreground"
                        : "border-b-transparent text-muted-foreground hover:text-foreground"
                    }`}
                  >
                    {item.label}
                  </button>
                ))}
              </div>

              <div
                id={`llm-local-panel-${activeSection}`}
                role="tabpanel"
                aria-labelledby={`llm-local-tab-${activeSection}`}
                className="space-y-4"
              >
              {readOnly && (
                <p role="status" className="text-xs text-muted-foreground">変更は管理者だけができます。いまの設定を表示しています。</p>
              )}
              {/* Users who cannot change settings see the values; every control inside is disabled. */}
              <fieldset disabled={readOnly} className="contents">

              {activeSection === "base" && deploymentHasMetadata && (
                <div
                  role="status"
                  aria-live="polite"
                  aria-label={`LLM deployment状態: ${effectiveLabel || "未指定"}`}
                  className="space-y-1 rounded-md border border-primary/40 bg-primary/5 p-3 text-xs"
                >
                  <div className="flex flex-wrap items-center gap-2">
                    <Badge variant={deploymentIsFixed ? "default" : "secondary"}>
                      {deploymentIsFixed ? "固定deployment" : "deployment"}
                    </Badge>
                    {effectiveLabel && (
                      <span className="font-medium">有効: {effectiveLabel}</span>
                    )}
                    {shownCatalog.deployment?.backend && (
                      <span className="text-muted-foreground">
                        backend: {shownCatalog.deployment.backend}
                      </span>
                    )}
                    {shownCatalog.deployment?.transport && (
                      <span className="text-muted-foreground">
                        transport: {shownCatalog.deployment.transport}
                      </span>
                    )}
                  </div>
                  {persistedLabel && persistedLabel !== effectiveLabel && (
                    <p className="text-muted-foreground">
                      保存済み設定: {persistedLabel}（deploymentの有効設定とは異なります）
                    </p>
                  )}
                  {shownCatalog.deployment?.reason && (
                    <p className="text-muted-foreground">理由: {shownCatalog.deployment.reason}</p>
                  )}
                </div>
              )}
              {catalogError?.kind === "refresh" && (
                <SettingsInlineNotice
                  action={refreshing ? undefined : { label: "もう一度", onClick: () => void loadCatalog(true, catalogError.provider ?? provider) }}
                >
                  {(shownCatalog.providers.find((item) => item.id === catalogError.provider)?.label ?? catalogError.provider ?? "候補")} の候補を更新できませんでした（前回の一覧を表示しています）
                </SettingsInlineNotice>
              )}
              {activeSection === "base" && failedProviders.length > 0 && (
                <div className="space-y-1" data-llm-provider-failures>
                  {failedProviders.map((item) => (
                    <SettingsInlineNotice
                      key={item.id}
                      action={refreshing ? undefined : { label: "再取得", onClick: () => void loadCatalog(true, item.id) }}
                    >
                      {item.label || item.id} の候補を取得できませんでした（前回の一覧を表示しています）
                    </SettingsInlineNotice>
                  ))}
                </div>
              )}
              {activeSection === "base" && connectionError && (
                <p role="alert" className="rounded-md border border-destructive/40 bg-destructive/5 p-2 text-xs text-destructive">
                  接続・ローカル設定の操作に失敗しました: {connectionError}
                </p>
              )}
              {activeSection === "roles" && (
                <>
                  {isAdmin && <DecisionModelSettingsSection />}
                  <LlmModelRoles state={modelSection} onOpenDetail={openDetail} canManage={isAdmin} />
                </>
              )}
              {activeSection === "cloud" && (
                <Button type="button" variant="ghost" size="xs" onClick={() => openSection("roles")}>‹ モデル へ戻る</Button>
              )}
              <Tabs value={modelTab} onValueChange={(value) => setModelTab(value as "language" | "vision" | "audio" | "video" | "clip_ingest" | "clip_ingest_strong" | "project_automation")}>
                {activeSection === "routing" && (
                  <div className="grid gap-2 sm:grid-cols-2 xl:grid-cols-5" aria-label="用途別の経路の一覧">
                    {[
                      {
                        id: "vision" as const,
                        markProvider: imageMode !== "off" && !classDrafts.vision.inherit ? classDrafts.vision.provider : "",
                        label: "画像認識",
                        route: imageMode === "off" ? "使わない" : classDrafts.vision.inherit ? "基本モデルを継承" : routeName(classDrafts.vision.provider, classDrafts.vision.customModel || classDrafts.vision.model),
                      },
                      {
                        id: "audio" as const,
                        markProvider: audioSource !== "local-stt" && audioSource !== "inherit" && audioSource !== "off" ? classDrafts.audio.provider : "",
                        label: "音声認識",
                        route: audioSource === "local-stt" ? `ローカルの音声認識 · ${speechEngineName(speechEngine)} ${speechModel}` : audioSource === "inherit" ? "基本モデルを継承" : audioSource === "off" ? "使わない" : routeName(classDrafts.audio.provider, classDrafts.audio.customModel || classDrafts.audio.model),
                      },
                      {
                        id: "video" as const,
                        markProvider: videoMode === "off" ? "" : classDrafts.video.provider,
                        label: "動画認識",
                        route: videoMode === "off"
                          ? "使わない"
                          : `自動 · 実行環境 ${mageVl.enabled === false ? "無効" : "有効"} · ${modelName(classDrafts.video.provider, classDrafts.video.customModel || classDrafts.video.model || mageVl.model)}`,
                      },
                      {
                        id: "clip_ingest" as const,
                        markProvider: !classDrafts.clip_ingest.inherit ? classDrafts.clip_ingest.provider : "",
                        label: "サイト解析（軽量）",
                        route: classDrafts.clip_ingest.inherit ? "基本モデルを継承" : routeName(classDrafts.clip_ingest.provider, classDrafts.clip_ingest.customModel || classDrafts.clip_ingest.model),
                      },
                      {
                        id: "clip_ingest_strong" as const,
                        markProvider: !classDrafts.clip_ingest_strong.inherit ? classDrafts.clip_ingest_strong.provider : "",
                        label: "サイト解析（高精度）",
                        route: classDrafts.clip_ingest_strong.inherit ? "軽量と同じ" : routeName(classDrafts.clip_ingest_strong.provider, classDrafts.clip_ingest_strong.customModel || classDrafts.clip_ingest_strong.model),
                      },
                      {
                        id: "project_automation" as const,
                        markProvider: !projectAutomationDraft.inherit ? projectAutomationDraft.provider : "",
                        label: "Project 自動化",
                        route: projectAutomationDraft.inherit
                          ? "基本モデルを継承"
                          : (projectAutomationDraft.provider ? routeName(projectAutomationDraft.provider, projectAutomationDraft.customModel || projectAutomationDraft.model) || "未設定" : "未設定"),
                      },
                    ].map((item) => (
                      <button
                        key={item.id}
                        type="button"
                        onClick={() => setModelTab(item.id)}
                        aria-pressed={modelTab === item.id}
                        data-testid={item.id === "project_automation" ? "routing-card-project-automation" : undefined}
                        className={`min-h-16 rounded-sm border border-l-2 px-3 py-2 text-left transition-colors ${modelTab === item.id ? "border-l-primary bg-primary/10" : "border-l-transparent bg-muted/35 hover:bg-muted"}`}
                      >
                        <span className="block text-xs font-medium">{item.label}</span>
                        <span className="mt-1 block truncate text-[10px] text-muted-foreground">{item.markProvider && <ProviderMark id={item.markProvider} label={providerName(item.markProvider)} className="size-4 inline-grid align-middle mr-1" />}{item.route}</span>
                      </button>
                    ))}
                  </div>
                )}
                 <TabsList variant="line" className={`w-full justify-start gap-1 rounded-none border-b border-border p-0 hidden`}>
                  {activeSection === "base" && <TabsTrigger value="language">基本モデル</TabsTrigger>}
                  {activeSection === "routing" && <TabsTrigger value="vision">画像認識</TabsTrigger>}
                  {activeSection === "routing" && <TabsTrigger value="audio">音声認識</TabsTrigger>}
                  {activeSection === "routing" && <TabsTrigger value="video">動画認識</TabsTrigger>}
                  {activeSection === "routing" && <TabsTrigger value="clip_ingest">サイト解析（軽量）</TabsTrigger>}
                  {activeSection === "routing" && <TabsTrigger value="clip_ingest_strong">サイト解析（高精度）</TabsTrigger>}
                  {activeSection === "routing" && <TabsTrigger value="project_automation">Project 自動化</TabsTrigger>}
                </TabsList>

                {activeSection === "routing" && <LlmMediaModelTabs
                  catalog={selectionCatalog ?? shownCatalog}
                  classDrafts={classDrafts}
                  setClassDrafts={setClassDrafts}
                  savingRouting={savingRouting}
                  imageMode={imageMode}
                  setImageMode={setImageMode}
                  videoMode={videoMode}
                  setVideoMode={setVideoMode}
                  mageVl={mageVl}
                  setMageVl={setMageVl}
                  visionProvider={visionProvider}
                  audioProvider={audioProvider}
                  clipIngestProvider={clipIngestProvider}
                  clipIngestProviders={clipIngestProviders}
                  audioSource={audioSource}
                  speechEngine={speechEngine}
                  speechModel={speechModel}
                  mediaProviders={mediaProviders}
                  saveRoutingSettings={saveRoutingSettings}
                />}
                {activeSection === "routing" && (
                  <LlmProjectAutomationRouting
                    draft={projectAutomationDraft}
                    setDraft={setProjectAutomationDraft}
                    providers={projectAutomationProviders}
                    saving={savingRouting}
                    onSave={() => saveRoutingSettings("project_automation")}
                  />
                )}
                <TabsContent value="language" className={activeSection === "base" ? "mt-3 space-y-3" : "hidden"}>
              <div className="space-y-1">
                <p className="text-sm">
                  現在の会話のモデル: <span title={mainRouteLabel}>{(effectiveProvider || current?.provider) && <ProviderMark id={(effectiveProvider || current?.provider)!} label={providerName(effectiveProvider || current?.provider)} className="size-4 inline-grid align-middle mr-1" />}{(effectiveProvider || current?.provider) ? routeName(effectiveProvider || current?.provider, effectiveModel || current?.model) : "未取得"}</span>
                  {isAdmin && (
                    <button
                      type="button"
                      className="ml-2 border-0 bg-transparent p-0 text-xs text-primary underline"
                      onClick={() => router.push(agentCompositionHref("chat"))}
                    >
                      （エージェント編成で変更 →）
                    </button>
                  )}
                </p>
              </div>
              <div className="grid min-w-0 grid-cols-1 gap-3 md:grid-cols-[220px_1fr]">
                <div className="min-w-0 space-y-1">
                  <div className="inline-flex items-center gap-1">
                    <Label className="text-xs">接続設定を見るプロバイダー</Label>
                    <HelpPopover label="接続設定を見るプロバイダー">ここで選んでも会話のモデルは切り替わりません。選んだプロバイダー・モデルの接続とローカルruntimeだけを設定します。</HelpPopover>
                  </div>
                  <div className="flex items-center gap-1"><ProviderMark id={provider} label={providerName(provider)} className="size-4" /><AppSelect
                    aria-label="LLMプロバイダー"
                    value={provider}
                    onChange={(event) => handleProviderChange(event.target.value)}
                    disabled={saving}
                    className="h-8 w-full rounded-lg border border-input bg-transparent px-2.5 text-sm outline-none focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50 dark:bg-input/30"
                  >
                    {providerOptions.map((item) => (
                      <option key={item.id} value={item.id} disabled={item.disabled}>
                        {item.label}
                      </option>
                    ))}
                  </AppSelect></div>
                </div>
                <div className="min-w-0 space-y-1">
                  <Label className="text-xs">モデル</Label>
                  <SearchableSelect
                    aria-label="LLMモデル"
                    value={customInputVisible ? CUSTOM_MODEL_OPTION : pickerModelId}
                    groups={modelGroups}
                    onValueChange={(value) => {
                      if (value === CUSTOM_MODEL_OPTION) {
                        setCustomPickedProvider(provider);
                        return;
                      }
                      setCustomPickedProvider(null);
                      handleModelChange(value);
                    }}
                    disabled={saving || !catalog}
                    className="w-full"
                  />
                </div>
              </div>

              {isAdmin && (
                <div className="flex justify-end">
                  <Dialog>
                    <DialogTrigger render={<Button size="sm" variant="outline" />}>
                      日次予算を設定
                    </DialogTrigger>
                    <DialogContent size="4xl" className="max-h-[85vh] overflow-y-auto">
                      <DialogHeader>
                        <DialogTitle>日次予算</DialogTitle>
                        <DialogDescription>組織で共有する停止上限を設定します。Base Modelの選択は保持されます。</DialogDescription>
                      </DialogHeader>
                      <FreeTeamSettingsPanel quotaOnly />
                    </DialogContent>
                  </Dialog>
                </div>
              )}

              {selectedProvider?.selection_kind !== "routing_profile" && customInputVisible && <div className={modelTab === "language" ? "space-y-1" : "hidden"}>
                <div className="inline-flex items-center gap-1">
                  <Label className="text-xs">カスタムモデルID</Label>
                  <HelpPopover label="カスタムモデルID">{providerHint(provider)}</HelpPopover>
                </div>
                <Input
                  value={customModel}
                  onChange={(event) => handleCustomModelChange(event.target.value)}
                  onKeyDown={(event) => {
                    if (event.key === "Enter") event.preventDefault();
                  }}
                  placeholder="候補にないモデルIDを直接入力"
                  disabled={saving}
                  className="h-8"
                />
                {selectedModel?.source === "cli-suggested" && (
                  <p className="text-[10px] text-amber-600">
                    この候補はCLIから取得した一覧ではありません。必要ならCLI側の最新モデル名をカスタムモデルIDに直接入力してください。
                  </p>
                )}
                {selectedModel?.source === "pull-suggested" && (
                  <p className="text-[10px] text-amber-600">
                    このOllama候補は未インストールの可能性があります。使用前に Pull してください。
                  </p>
                )}
                {provider === "openai_compatible_local"
                  && selectedModelId.trim()
                  && !showLlamaCppPanel && (
                    <p className="text-[10px] text-muted-foreground">
                      この候補は既存の専用local launcherが管理するため、generic llama.cpp設定は適用しません。
                    </p>
                  )}
              </div>}

              {managedLocalRuntime === "strata" && (
                <StrataRuntimePanel
                  key={`${selectedModelId}:${localRuntimeStatus?.strata ? "ready" : "loading"}`}
                  status={localRuntimeStatus}
                  task={localRuntimeTask}
                  busy={localRuntimeLoading || localRuntimePreparing}
                  onAction={startLocalRuntimePrepare}
                  onCancel={cancelLocalRuntimePrepare}
                />
              )}
              {showManagedLocalRuntimePanel && managedLocalRuntime !== "strata" && (
                <ManagedLocalRuntimePanel
                  status={localRuntimeStatus}
                  task={localRuntimeTask}
                  loading={localRuntimeLoading}
                  preparing={localRuntimePreparing}
                  runtimeSettings={managedLocalRuntimeSettings}
                  runtimeProfile={managedLocalRuntimeProfile}
                  onStart={startLocalRuntimePrepare}
                />
              )}
              {showManagedLocalRuntimePanel
                && localRuntimePrepared(localRuntimeStatus)
                && !(current?.provider === provider && current.model === selectedModelId) && (
                  <p role="status" className="text-xs text-muted-foreground">
                    準備できています。会話に使うには、エージェント編成でこのモデルを選びます。
                  </p>
                )}
                </TabsContent>
              </Tabs>

              <div className={activeSection === "privacy" ? "space-y-4" : "hidden"} aria-hidden={activeSection !== "privacy"}>
                  <p className="inline-flex items-center gap-1 text-xs text-muted-foreground">
                    外部への送信の保護と、ローカルの実行環境です。
                    <HelpPopover label="保護・実行環境について">
                      外部への送信の保護、提供元の表示、提供元ごとの経路、ローカルの実行環境を管理します。
                    </HelpPopover>
                  </p>
                  {activeSection === "privacy" && <EmbeddingRuntimePanel isAdmin={isAdmin} />}
                  <LlmProviderVisibilitySettings
                    providers={catalog?.providers ?? []}
                    globalVisibility={catalog?.provider_visibility}
                    isAdmin={isAdmin}
                  />

                  {provider === "openrouter" && (
                    <OpenRouterProviderRouting model={model} />
                  )}

                  {provider === "openai_compatible_local" && (
                    <div className="space-y-3">
                      <section
                        aria-label="llama.cpp model root設定"
                        className="space-y-3 rounded-md border border-emerald-500/30 bg-emerald-50/30 p-3 dark:bg-emerald-950/10"
                      >
                        <div className="inline-flex items-center gap-1">
                          <h3 className="text-xs font-semibold">llama.cpp model root</h3>
                          <HelpPopover label="llama.cpp model root">
                            <p>managed modelの保存・検出先です。実行ファイルのruntime rootとは分離されています。</p>
                            <p>空欄で保存するとrepository-localの既定値へ戻ります。環境変数由来の有効値は入力欄へ自動コピーしません。</p>
                          </HelpPopover>
                        </div>
                        <div className="space-y-1">
                          <Label className="text-xs" htmlFor="llama-cpp-model-root">モデル保存先（任意のdirectory）</Label>
                          <Input
                            id="llama-cpp-model-root"
                            aria-label="llama.cpp model root"
                            value={llamaCppDraft.model_root ?? ""}
                            onChange={(event) => setLlamaCppDraft((current) => ({
                              ...current,
                              model_root: event.target.value,
                            }))}
                            placeholder="空欄で既定値を使用"
                            disabled={!isAdmin || llamaCppModelRootLoading || llamaCppModelRootSaving || saving}
                          />
                        </div>
                        <div className="grid gap-1 text-[10px] text-muted-foreground sm:grid-cols-3">
                          <p>現在: <code className="break-all">{llamaCppModelRootState?.model_root || "未取得"}</code></p>
                          <p>既定: <code className="break-all">{llamaCppModelRootState?.model_root_default || "未取得"}</code></p>
                          <p>source: <code>{llamaCppModelRootState?.model_root_source || "未取得"}</code></p>
                        </div>
                        {llamaCppModelRootError && (
                          <p role="alert" className="rounded border border-destructive/40 bg-destructive/5 p-2 text-xs text-destructive">
                            {llamaCppModelRootError}
                          </p>
                        )}
                        <div className="flex flex-wrap items-center gap-2">
                          <Button
                            size="sm"
                            variant="outline"
                            onClick={() => void saveLlamaCppModelRoot()}
                            disabled={!isAdmin || llamaCppModelRootLoading || llamaCppModelRootSaving || saving}
                          >
                            {llamaCppModelRootSaving ? <Loader2 className="mr-1 size-3 animate-spin" /> : null}
                            model rootを保存
                          </Button>
                          <Button
                            size="sm"
                            variant="ghost"
                            onClick={() => void saveLlamaCppModelRoot("")}
                            disabled={!isAdmin || llamaCppModelRootLoading || llamaCppModelRootSaving || saving}
                          >
                            既定値に戻す
                          </Button>
                        </div>
                      </section>
                      {showLlamaCppPanel && (
                        <LlamaCppRuntimePanel
                          selectedModelId={selectedModelId}
                          runtimeProfile={llamaCppRuntimeProfile}
                          runtimeSettings={llamaCppRuntimeSettings}
                          draft={llamaCppDraft}
                          setDraft={setLlamaCppDraft}
                          saving={saving}
                          error={llamaCppError}
                          onSave={handleLlamaCppSettingsSave}
                        />
                      )}
                    </div>
                  )}

                  {isAdmin && selectedProvider?.selection_kind === "routing_profile" && (
                    <FreeTeamSettingsPanel />
                  )}

                  <LlmExternalPrivacySettings
                    value={externalPrivacy}
                    onChange={setExternalPrivacy}
                    onSave={saveExternalPrivacySettings}
                    saving={savingRouting}
                    localModelOptions={localPrivacyModelOptions}
                  />
              </div>

              {activeSection === "free-team" && isAdmin && <FreeTeamSettingsPanel />}

              <div className={activeSection === "cloud" ? "block" : "hidden"} aria-hidden={activeSection !== "cloud"}>
                <LlmCloudAdvisorSettings
                  isAdmin={isAdmin}
                  value={cloudAdvisor}
                  onChange={setCloudAdvisor}
                  onSave={saveCloudAdvisorSettings}
                  saving={savingRouting}
                  privacy={externalPrivacy}
                  chatgptWeb={chatgptWeb}
                  providerOptions={cloudAdvisorProviderIds.map((id) => ({
                    id,
                    label: id === "openai"
                      ? "OpenAI"
                      : id === "deepinfra"
                        ? "DeepInfra"
                        : id === "chatgpt-web" || id === "chatgpt_web"
                          ? "Web ChatGPT"
                          : id,
                  }))}
                />
              </div>

              <div className={activeSection === "base" ? "block" : "hidden"} aria-hidden={activeSection !== "base"}>
              <LlmModelGroupsPanel
                catalog={selectionCatalog ?? shownCatalog}
                imageMode={imageMode}
                setImageMode={setImageMode}
                classDrafts={classDrafts}
                setClassDrafts={(update) => setClassDrafts((previous) => ({ ...previous, ...(typeof update === "function" ? update(previous) : update) }))}
                savingRouting={savingRouting}
                connection={{
                  selectedModelId,
                  selectedProvider,
                  baseUrl,
                  setBaseUrl,
                  apiKey,
                  setApiKey,
                  reasoningEffort,
                  setReasoningEffort,
                  saving,
                  hasProviderSettings,
                  showConnectionSettings,
                  showReasoningEffort,
                  handleProviderSettingsSave,
                  unsavableReason: catalog ? null : UNLOADED_REASON,
                }}
              />
              </div>

              {activeSection === "base" && provider === "hiapi" && <HiapiCampaignSettings isAdmin={isAdmin} />}
              {activeSection === "base" && isFreeCloudProvider(provider) && <FreeCloudSettings provider={provider} isAdmin={isAdmin} />}

              {activeSection === "base" && <div className="flex flex-wrap items-center gap-2">
                {selectedProvider?.selection_kind !== "routing_profile" && <Button
                  size="sm"
                  variant="outline"
                  onClick={() => loadCatalog(true, provider)}
                  disabled={refreshing || saving}
                >
                  <RefreshCcw className={`mr-1 size-3 ${refreshing ? "animate-spin" : ""}`} />
                  選択中の候補を更新
                </Button>}
                {saving && (
                  <span className="inline-flex items-center gap-1 text-xs text-muted-foreground">
                    <Loader2 className="size-3 animate-spin" />
                    保存中...
                  </span>
                )}
                {selectedProvider?.availability?.state === "standby" && (
                  <span className="text-xs text-muted-foreground" role="status">
                    {/[ぁ-んァ-ヶ一-龠]/.test(selectedProvider.availability.message ?? "") ? selectedProvider.availability.message : "停止中（送信時に自動起動）"}
                  </span>
                )}
                {selectedProvider && !selectedProvider.refreshed && (
                  <span className="text-xs text-muted-foreground">
                    表示中: {providerSourceLabel(selectedProvider.source)}
                  </span>
                )}
              </div>}

              {activeSection === "base" && provider === "ollama" && (
                  <div className="space-y-3 rounded-md border border-border dark:border-[#333335] bg-muted/45 dark:bg-[#242426]/45 p-3">
                  <div className="flex flex-wrap items-end gap-2">
                    <div className="min-w-64 flex-1 space-y-1">
                      <Label className="text-xs">Ollama model tag</Label>
                      <Input
                        value={pullInput}
                        onChange={(event) => setPullInput(event.target.value)}
                        placeholder="llama3.2:3b"
                        className="h-8"
                      />
                    </div>
                    <Button
                      size="sm"
                      variant="outline"
                      onClick={startPull}
                      disabled={pulling || !pullInput.trim()}
                    >
                      {pulling ? (
                        <Loader2 className="mr-1 size-3 animate-spin" />
                      ) : (
                        <Download className="mr-1 size-3" />
                      )}
                      Pull
                    </Button>
                  </div>

                  {task && (
                    <div className="space-y-2 rounded border p-3">
                      <div className="flex items-center justify-between gap-3 text-xs">
                        <span className="font-medium">{task.model}</span>
                        <Badge variant={task.error ? "destructive" : "secondary"}>
                          {task.status}
                        </Badge>
                      </div>
                      <div className="h-2 overflow-hidden rounded bg-muted">
                        <div
                          className="h-full bg-primary transition-all"
                          style={{ width: `${percent}%` }}
                        />
                      </div>
                      <div className="flex justify-between gap-3 text-xs text-muted-foreground">
                        <span>{task.error ? "ダウンロードできませんでした" : task.done ? "完了しました" : "ダウンロード中"}</span>
                        <span>
                          {percent}% {formatBytes(task.completed)} / {formatBytes(task.total)}
                        </span>
                      </div>
                      {task.error && <p className="text-xs text-destructive">{task.error}</p>}
                    </div>
                  )}
                </div>
              )}

              {activeSection === "base" && <Separator />}

              {activeSection === "base" && <div className="space-y-2">
                <div className="flex items-center justify-between gap-2">
                  <p className="text-xs font-medium">
                    {selectedProvider?.label ?? provider} の候補
                  </p>
                  <Badge variant="secondary">
                    {selectedProvider?.models.length ?? 0}件
                  </Badge>
                </div>
                <div className="flex flex-col gap-2 md:flex-row md:items-center md:justify-between">
                  <div className="relative md:max-w-sm md:flex-1">
                    <Search className="pointer-events-none absolute left-2.5 top-1/2 size-3.5 -translate-y-1/2 text-muted-foreground" />
                    <Input
                      value={modelSearch}
                      onChange={(event) => setModelSearch(event.target.value)}
                      placeholder="候補を検索"
                      className="h-8 pl-8"
                    />
                  </div>
                  <div className="flex items-center justify-between gap-2 text-xs text-muted-foreground md:justify-end">
                    <span>
                      {filteredModels.length
                        ? `${modelPageStart + 1}-${modelPageStart + visibleModels.length} / ${filteredModels.length}件`
                        : "0件"}
                    </span>
                    <div className="flex items-center gap-1">
                      <Button
                        type="button"
                        size="sm"
                        variant="outline"
                        className="h-8 px-2 text-xs"
                        onClick={() => setModelPage((page) => Math.max(1, page - 1))}
                        disabled={currentModelPage <= 1}
                      >
                        前へ
                      </Button>
                      <span className="min-w-14 text-center">
                        {currentModelPage} / {totalModelPages}
                      </span>
                      <Button
                        type="button"
                        size="sm"
                        variant="outline"
                        className="h-8 px-2 text-xs"
                        onClick={() => setModelPage((page) => Math.min(totalModelPages, page + 1))}
                        disabled={currentModelPage >= totalModelPages}
                      >
                        次へ
                      </Button>
                    </div>
                  </div>
                </div>
                <div className="grid gap-2 md:grid-cols-2">
                  {visibleModels.map((item) => {
                    const canDelete = provider === "ollama" && item.installed;
                    const isDeleting = deletingModel === item.id;
                    return (
                     <div
                       key={item.id}
                       className={`flex min-h-14 items-center gap-2 rounded-sm border border-border dark:border-[#333335] px-3 py-2 transition-colors hover:bg-muted dark:bg-[#242426] ${
                           selectedModelId === item.id ? "border-primary bg-primary/10" : "bg-background dark:bg-[#131313]"
                         }`}
                      >
                        <button
                          type="button"
                          onClick={() => handleModelChange(item.id)}
                          disabled={saving}
                          className="min-w-0 flex-1 text-left"
                        >
                          <div className="flex items-center justify-between gap-2">
                            <p className="truncate text-xs font-medium"><ProviderMark id={provider} label={providerName(provider)} className="size-4 inline-grid align-middle mr-1" />{item.label}</p>
                            {modelSourceLabel(item) && (
                              <Badge
                                variant={item.source === "pull-suggested" ? "secondary" : "default"}
                                className="shrink-0 text-[10px]"
                              >
                                {modelSourceLabel(item)}
                              </Badge>
                            )}
                          </div>
                          <p className="mt-1 truncate text-[10px] text-muted-foreground">
                            {modelSummary(item)}
                          </p>
                        </button>
                        {canDelete && (
                          <Button
                            type="button"
                            size="icon"
                            variant="ghost"
                            className="size-8 shrink-0 text-muted-foreground hover:text-destructive"
                            onClick={() => void deleteOllamaModel(item.id)}
                            disabled={Boolean(deletingModel)}
                            title={`${item.id} を削除`}
                            aria-label={`${item.id} を削除`}
                          >
                            {isDeleting ? (
                              <Loader2 className="size-3 animate-spin" />
                            ) : (
                              <Trash2 className="size-3" />
                            )}
                          </Button>
                        )}
                      </div>
                    );
                  })}
                </div>
              </div>}

              {activeSection === "base" && <Separator />}

              </fieldset>
              </div>
              {sectionItems
                .filter((item) => item.id !== activeSection)
                .map((item) => (
                  <div
                    key={item.id}
                    id={`llm-local-panel-${item.id}`}
                    role="tabpanel"
                    aria-labelledby={`llm-local-tab-${item.id}`}
                    hidden
                  />
                ))}
            </>
          ) : catalogError ? (
            <SettingsInlineNotice
              tone="error"
              action={{ label: "再読み込み", onClick: () => void loadCatalog(false) }}
            >
              モデルの一覧を読み込めませんでした。少し待ってから読み込み直してください。
            </SettingsInlineNotice>
          ) : (
            <div className="flex items-center gap-2 text-sm text-muted-foreground">
              <Loader2 className="size-3 animate-spin" />
              取得中...
            </div>
          )}
        </div>
      )}
    </div>
  );
}
