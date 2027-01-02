"use client";

import { ProviderMark } from "@/components/chat/chat-model-picker";


import { describeSettingsReadError, describeSettingsSaveError } from "./settings-connection";
import { useCallback, useEffect, useMemo, useRef, useState, type DragEvent, type ReactNode } from "react";
import { GripVertical, Search, Settings2 } from "lucide-react";
import { toast } from "sonner";
import { AppSelect } from "@/components/ui/app-select";
import { Button } from "@/components/ui/button";
import { useRouter } from "next/navigation";
import { agentCompositionHref } from "./agent-map/agent-map-links";
import { HelpPopover } from "@/components/ui/help-popover";
import { Input } from "@/components/ui/input";
// The Free Team settings are a tab of the 言語モデル page; the button asks the page to open it.
import { requestFreeTeamDialog } from "./free-team-dialog-request";
import { pyFetch } from "./llm-model-section-types";
import { cn } from "@/lib/utils";
import { isChatUsableModel, modelsUsableFor } from "@/lib/model-purpose";
import { freeRouteDisplayClass } from "@/lib/model-picker";
import { useProviderBilling } from "@/hooks/use-provider-billing";
import { MODEL_ID_ONLY_TITLE, providerLabel } from "@/lib/provider-labels";
import {
  BILLING_LABELS,
  advisorBillingClass,
  buildBillingContext,
  displayRouteBilling,
  freeQuotaText,
  hasRouteBilling,
  parseServerBillingClasses,
  quotaPoolAmount,
  quotaPoolNames,
  sortQuotaPools,
  FREE_TEAM_POOL_LABELS,
  ROUTE_DISPLAY_ORDER,
  modelRouteDisplayClass,
  routeBillingClass,
  routeBillingVariants,
  type BillingClass,
  type ServerBillingClasses,
  type BillingContext,
  type FreeTeamCandidate,
  type FreeTeamCredential,
  type FreeTeamQuotaPool,
} from "@/lib/model-role-billing";
import { ModelRolesConflictError, GLOBAL_ROUTE_ROLES, WORK_ROLE_LABELS, modelRolesApi, routeLabel, type ModelRoles, type ModelRoute, type GlobalRouteRole } from "@/lib/model-roles-api";
import type { useLlmModelSection } from "./llm-model-section-state";
import type { RoutingSaveScope } from "./llm-model-section-state";

type SectionState = ReturnType<typeof useLlmModelSection>;
type DetailTarget = { section: "routing"; tab: "vision" | "audio" | "video" | "clip_ingest" | "clip_ingest_strong" | "project_automation" } | { section: "cloud" } | { section: "base" };

/** A model offered in the palette. */
/** `image` / `audio`: the role may take it; `imageKnown` / `audioKnown`: the catalog says so (else 未確認). */
type Candidate = { provider: string; providerLabel: string; model: string; label: string; chat: boolean; imageGeneration: boolean; image: boolean; audio: boolean; imageKnown: boolean; audioKnown: boolean };
type RoleId = "vision" | "audio" | "video" | "clip_ingest" | "clip_ingest_strong" | "project_automation" | "advisor" | "image_generation";

const BILLING_TONE: Record<BillingClass, string> = {
  free: "border-emerald-500/40 bg-emerald-500/10 text-emerald-700 dark:text-emerald-300",
  subscription: "border-sky-500/40 bg-sky-500/10 text-sky-700 dark:text-sky-300",
  paid: "border-amber-500/40 bg-amber-500/10 text-amber-800 dark:text-amber-200",
  local: "border-border bg-muted/50 text-muted-foreground",
};
const DEFAULT_IMAGE_MODEL = "gemini-3-pro-image-preview";
/** speech_recognition.engines keys (src/config_defaults.py) as product names. */
/** The palette's two lists: chat-like roles take chat models, 画像生成 takes image-generation models. */
/** Models shown per palette group (提供元 · 区分) before 「さらに N 件」. */
const PALETTE_GROUP_PREVIEW = 5;
const PALETTE_SECTIONS: { id: string; label: string; includes: (candidate: Candidate) => boolean }[] = [
  { id: "chat", label: "会話・仕事", includes: candidate => candidate.chat },
  { id: "image_generation", label: "画像生成", includes: candidate => candidate.imageGeneration },
];
const SPEECH_ENGINE_LABELS: Record<string, string> = { whisper: "Whisper", parakeet: "Parakeet", gemini: "Gemini" };
const WORK_ROLE_HELP: Record<GlobalRouteRole, string> = {
  title: "会話の題名を作るモデルです。",
  code: "Agent がコードを書く・読むときのモデルです。空なら会話と同じモデルを使います。Agent ごとの上書きは Operations の Agent 画面で設定します。",
  review: "Agent がレビューや確認をするときのモデルです。空なら会話と同じモデルを使います。",
  research: "Agent が調査や計画を立てるときのモデルです。空なら会話と同じモデルを使います。",
  summarize: "要約や短い整理に使うモデルです。空なら会話と同じモデルを使います。",
};

async function readJson<T>(path: string): Promise<T> {
  return pyFetch<T>(path, { cache: "no-store" });
}

function Choice({ label, value, onChange, choices, disabled }: { label: string; value: string; onChange: (value: string) => void; choices: Array<{ value: string; label: string }>; disabled?: boolean }) {
  return <AppSelect aria-label={label} size="sm" className="h-6 text-xs" value={value} onValueChange={onChange} disabled={disabled}>
    {choices.map(choice => <option key={choice.value} value={choice.value}>{choice.label}</option>)}
  </AppSelect>;
}

function BillingBadge({ billing, quota }: { billing: BillingClass; quota?: string | null }) {
  return <span className={cn("shrink-0 whitespace-nowrap rounded-full border px-1.5 py-px text-xs", BILLING_TONE[billing])}>{BILLING_LABELS[billing]}{quota ? ` · ${quota}` : ""}</span>;
}

/** A row whose setting has not been read: never a guessed route or billing class. */
function UnloadedChip({ failed }: { failed: boolean }) {
  return <span className="inline-flex items-center rounded-md border border-dashed px-2 py-1 text-xs text-muted-foreground" data-unloaded-route>{failed ? "読み込めませんでした" : "確認中"}</span>;
}

/** An id with no display name: shown, but small and muted. */
function RawId({ children }: { children: ReactNode }) {
  return <span className="font-normal text-xs text-muted-foreground">{children}</span>;
}

/** A model shown by its id because no display name was read: monospace and muted, so it reads as an id. */
function ModelId({ id }: { id: string }) {
  return <span className="font-mono font-normal text-xs text-muted-foreground" title={MODEL_ID_ONLY_TITLE}>{id}</span>;
}

function RouteChip({ label, title, billing, quota, muted, children }: { label: ReactNode; title?: string; billing: BillingClass | null; quota?: string | null; muted?: boolean; children?: ReactNode }) {
  return <span className={cn("inline-flex min-w-0 max-w-full items-center gap-1.5 rounded-md border bg-card px-2 py-1 text-xs", muted && "opacity-50")} title={title}>
    <span className="min-w-0 truncate font-medium">{label}</span>
    {billing ? <BillingBadge billing={billing} quota={quota} /> : null}
    {children}
  </span>;
}

/** Role column wide enough for the longest title (サイト解析（高精度）) with its help icon. */
const ROLE_GRID = "sm:grid-cols-[11rem_minmax(0,1fr)_auto]";

function RoleRow({ title, help, accepts, active, onDrop, onAssign, assignable, primary, controls, onDetail, children, canManage = true }: {
  canManage?: boolean;
  title: string;
  help: string;
  /** Whether the model being dragged or picked can be used for this role. */
  accepts: boolean | null;
  active: boolean;
  onDrop: () => void;
  onAssign: () => void;
  assignable: boolean;
  primary: ReactNode;
  controls?: ReactNode;
  onDetail?: () => void;
  children?: ReactNode;
}) {
  const [over, setOver] = useState(false);
  return <li
    className={cn("grid min-w-0 gap-2 p-3 transition-colors sm:items-start", ROLE_GRID,
      accepts === true && "bg-primary/5", accepts === false && "opacity-60", over && accepts && "ring-2 ring-inset ring-primary")}
    data-role-row={title}
    {...(canManage ? {
      onDragOver: (event: DragEvent) => { if (accepts) { event.preventDefault(); setOver(true); } },
      onDragLeave: () => setOver(false),
      onDrop: (event: DragEvent) => { event.preventDefault(); setOver(false); if (accepts) onDrop(); },
    } : {})}
  >
    <div className="flex items-center gap-1 text-sm font-semibold"><span className="whitespace-nowrap">{title}</span><HelpPopover label={title}>{help}</HelpPopover></div>
    <div className="flex min-w-0 flex-col gap-2">
      <div className="flex min-w-0 flex-wrap items-center gap-1.5">
        <span className="text-xs font-semibold text-muted-foreground">1</span>
        {primary}
        {canManage && active && assignable ? <Button type="button" size="xs" onClick={onAssign}>ここに設定</Button> : null}
      </div>
      {children}
    </div>
    <div className="flex flex-wrap items-center gap-1.5">
      {controls}
      {onDetail ? <Button type="button" size="xs" variant="ghost" onClick={onDetail} aria-label={`${title}の詳細`}><Settings2 className="size-3.5" />詳細</Button> : null}
    </div>
  </li>;
}

/**
 * One screen for "which model does each job". A role's first model is saved to
 * the settings the runtime already reads; only the chat fallback order and the
 * image-generation model live in the role table.
 */
export function LlmModelRoles({ state, onOpenDetail, canManage = true }: { state: SectionState; onOpenDetail: (target: DetailTarget) => void; canManage?: boolean }) {
  const {
    providerOptions, provider: chatProvider, selectedModelId,
    classDrafts, setClassDrafts, imageMode, setImageMode, videoMode, setVideoMode, mageVl,
    clipIngestProviders, projectAutomationProviders, projectAutomationDraft, setProjectAutomationDraft,
    cloudAdvisor, setCloudAdvisor, cloudAdvisorProviderIds, saveRoutingSettings, saveCloudAdvisorSettings, savingRouting,
  } = state;
  // The local STT chip names the engine and model, so it does not repeat the 「ローカル STT」 choice beside it.
  const speechEngine = (state.speechRecognition?.current_engine || "whisper").trim().toLowerCase();
  const speechModel = state.speechRecognition?.engines?.[speechEngine]?.model || "";
  const speechName = [SPEECH_ENGINE_LABELS[speechEngine] ?? speechEngine, speechModel].filter(Boolean).join(" ");
  // Which providers allow paid routes (GET /llm/models paid_route_providers), as every picker reads it.
  const { permissions: paidPermissions } = useProviderBilling(canManage);
  const [roles, setRoles] = useState<ModelRoles | null>(null);
  const [rolesError, setRolesError] = useState<string | null>(null);
  const [billing, setBilling] = useState<BillingContext>({ freeRoutes: new Map() });
  // The main model's own mark (OpenAI / OpenRouter: 無料枠 or 従量課金), set in エージェント編成.
  // "failed" is kept apart from "free": a failed read never turns into a billing class.
  const [mainBilling, setMainBilling] = useState<"paid" | "free" | "loading" | "failed">("loading");
  useEffect(() => {
    let active = true;
    void readJson<{ llm_billing?: string | null }>("/llm/engine?include_available=false").then(
      data => { if (active) setMainBilling(data?.llm_billing === "paid" ? "paid" : "free"); },
      () => { if (active) setMainBilling("failed"); },
    );
    return () => { active = false; };
  }, [chatProvider, selectedModelId]);
  const [quotaPools, setQuotaPools] = useState<FreeTeamQuotaPool[]>([]);
  const [freeTeam, setFreeTeam] = useState<{ credentials: FreeTeamCredential[]; candidates: FreeTeamCandidate[] }>({ credentials: [], candidates: [] });
  const [quotaError, setQuotaError] = useState<string | null>(null);
  const [search, setSearch] = useState("");
  const [openGroups, setOpenGroups] = useState<Set<string>>(() => new Set());
  const [picked, setPicked] = useState<Candidate | null>(null);
  const [dragged, setDragged] = useState<Candidate | null>(null);
  // Save after React has applied the draft, so the save sees the new values.
  const [saveRequest, setSaveRequest] = useState<{ id: number; scope: RoutingSaveScope | "advisor" } | null>(null);
  const handledSave = useRef(0);

  // The server's class for each saved role route (`billing_classes`), so badges show what the server applies.
  const [serverBilling, setServerBilling] = useState<ServerBillingClasses>({});

  const loadRoles = useCallback(async () => {
    try {
      const data = await readJson<Partial<ModelRoles> & { billing_classes?: unknown }>("/model-roles");
      setRoles({ version: Number(data?.version ?? 0) || 0, roles: data?.roles && typeof data.roles === "object" ? data.roles : {} });
      setServerBilling(parseServerBillingClasses(data?.billing_classes));
      setRolesError(null);
    } catch (error) {
      setRolesError(describeSettingsReadError(error, "役割の設定"));
    }
  }, []);

  const loadFreeTeamQuota = useCallback(async () => {
    // Free Team quotas and credentials are administrator data.
    if (!canManage) return;
    try {
      const [settings, usage] = await Promise.all([
        readJson<{ credentials?: FreeTeamCredential[]; candidates?: FreeTeamCandidate[]; profile?: { pools?: Record<string, unknown> } }>("/free-team/settings"),
        readJson<{ quota_pools?: FreeTeamQuotaPool[] }>("/free-team/usage"),
      ]);
      const pools = usage.quota_pools ?? [];
      setQuotaPools(pools);
      setFreeTeam({ credentials: settings.credentials ?? [], candidates: settings.candidates ?? [] });
      setBilling(buildBillingContext(settings.credentials ?? [], settings.candidates ?? [], pools));
      setQuotaError(null);
    } catch (error) {
      setQuotaError(describeSettingsReadError(error, "Free Team の残量"));
    }
  }, [canManage]);

  useEffect(() => {
    const task = window.setTimeout(() => {
      void loadRoles();
      void loadFreeTeamQuota();
    }, 0);
    return () => window.clearTimeout(task);
  }, [loadRoles, loadFreeTeamQuota]);

  useEffect(() => {
    if (!saveRequest || handledSave.current === saveRequest.id) return;
    handledSave.current = saveRequest.id;
    void (saveRequest.scope === "advisor" ? saveCloudAdvisorSettings() : saveRoutingSettings(saveRequest.scope));
  }, [saveRequest, saveRoutingSettings, saveCloudAdvisorSettings]);
  const requestSave = (scope: RoutingSaveScope | "advisor") => setSaveRequest(current => ({ id: (current?.id ?? 0) + 1, scope }));

  // What each model can be used for comes from the shared purposes helper (backend `purposes` first). Models that are
  // neither chat nor image-generation models (realtime, audio output, transcription, embedding…) are not offered.
  const candidates = useMemo<Candidate[]>(() => providerOptions
    .filter(item => item.selection_kind !== "routing_profile")
    .flatMap(item => {
      const models = item.models.filter(option => option.selection_kind !== "routing_profile");
      const ids = (purpose: "vision" | "audio" | "image_generation") => new Set(modelsUsableFor(models, purpose).map(option => option.id));
      const vision = ids("vision"), audio = ids("audio"), imageGeneration = ids("image_generation");
      return models.map(option => ({
        provider: item.id, providerLabel: item.label || item.id, model: option.id, label: option.label || option.id,
        chat: isChatUsableModel(option), imageGeneration: imageGeneration.has(option.id), image: vision.has(option.id), audio: audio.has(option.id),
        imageKnown: option.media?.image === true, audioKnown: option.media?.audio === true,
      })).filter(candidate => candidate.chat || candidate.imageGeneration);
    }),
  [providerOptions]);

  // The palette classifies a model as the pickers do (modelRouteDisplayClass), on the route it would be
  // assigned with: its first billing variant (free first; OpenRouter's paid models only have the paid one).
  const paletteClass = (candidate: Candidate) => modelRouteDisplayClass(
    { kind: "llm", provider: candidate.provider, model: candidate.model, billing: routeBillingVariants(candidate.provider, candidate.model)[0] === "paid" ? "paid" : null },
    { context: billing, server: serverBilling },
  );
  const billingOf = useCallback((provider: string, model: string) => routeBillingClass(provider, model, billing), [billing]);
  const quotaOf = useCallback((provider: string, model: string) => freeQuotaText(provider, model, billing), [billing]);
  const routeBilling = (route: ModelRoute): BillingClass => displayRouteBilling(route, billing, serverBilling);
  /** Billing of a model-routing class route (no mark: OpenAI / OpenRouter run on the free quota only). */
  const llmBilling = (provider: string, model: string): BillingClass => displayRouteBilling({ kind: "llm", provider, model }, billing, serverBilling);
  // What is loaded decides what can be shown: the chat route comes from GET /llm/models (`current`), the role table from
  // GET /model-roles, the class routes / advisor from GET /settings. Until one is read (or when it failed) its rows show
  // 確認中 / 読み込めませんでした and stay out of the paid-role summary; the drafts' defaults are never classified.
  const chatLoaded = Boolean(state.catalog?.current);
  const settingsLoaded = !state.settingsReadError;
  const rolesLoaded = roles !== null;
  const chatBilling: BillingClass | null = !chatLoaded ? null
    : hasRouteBilling(chatProvider) ? (mainBilling === "paid" || mainBilling === "free" ? mainBilling : null)
      : billingOf(chatProvider, selectedModelId);
  // Display names come from the provider catalog; an id that has none is shown small and muted.
  const catalog = useMemo(() => new Map(providerOptions.map(item => [item.id, item])), [providerOptions]);
  const labelOf = useCallback((provider: string, model: string) => {
    const item = catalog.get(provider);
    return { provider: providerLabel(provider, catalog), model: item?.models.find(option => option.id === model)?.label?.trim() || null };
  }, [catalog]);
  const routeName = (provider: string, model: string, emptyModel = "既定"): ReactNode => {
    const label = labelOf(provider, model);
    return <><ProviderMark id={provider} label={label.provider} className="size-4 inline-grid align-middle mr-1" />{label.provider} · {model ? label.model ?? <ModelId id={model} /> : emptyModel}</>;
  };
  /** The chip's badge already says 無料枠 / 従量課金, so the label is the bare route. */
  const chipLabel = (route: ModelRoute): ReactNode => route.kind === "pool"
    ? <>Free Team · {FREE_TEAM_POOL_LABELS[route.pool_id] ?? <RawId>{route.pool_id}</RawId>}</>
    : routeName(route.provider, route.model);
  const chipTitle = (route: ModelRoute) => route.kind === "pool" ? routeLabel(route) : `${route.provider} / ${route.model}`;
  const poolNames = useMemo(() => quotaPoolNames(quotaPools, freeTeam.credentials, freeTeam.candidates, labelOf), [quotaPools, freeTeam, labelOf]);
  const credentialProvider = (pool: FreeTeamQuotaPool) => freeTeam.credentials.find(item => item.id === pool.credential_profile_id)?.provider;

  const clipIds = useMemo(() => new Set(clipIngestProviders.map(item => item.id)), [clipIngestProviders]);
  const automationIds = useMemo(() => new Set(projectAutomationProviders.map(item => item.id)), [projectAutomationProviders]);
  const advisorIds = useMemo(() => new Set(cloudAdvisorProviderIds), [cloudAdvisorProviderIds]);
  const accepts: Record<RoleId, (candidate: Candidate) => boolean> = {
    vision: candidate => candidate.chat && candidate.image,
    audio: candidate => candidate.chat && candidate.audio,
    video: () => false,
    clip_ingest: candidate => candidate.chat && clipIds.has(candidate.provider),
    clip_ingest_strong: candidate => candidate.chat && clipIds.has(candidate.provider),
    project_automation: candidate => candidate.chat && automationIds.has(candidate.provider),
    advisor: candidate => candidate.chat && advisorIds.has(candidate.provider),
    image_generation: candidate => candidate.imageGeneration && candidate.provider === "gemini",
  };
  // Every palette role saves only provider + model (model_routing.classes.*, cloud_advisor.*, and a Gemini route in
  // image_generation, which cannot carry a billing mark), so a model goes there only when it can run as a free route:
  // the same rule as the pickers (lib/model-picker canSaveAsFreeRoute). Until the provider permissions are read,
  // nothing is known to be allowed, so gated providers stay closed rather than open.
  const freeRouteOptions = { permissions: paidPermissions ?? {}, context: billing };
  const freeRouteOf = (candidate: Candidate) => freeRouteDisplayClass(candidate.provider, candidate.model, freeRouteOptions);
  const shapeAccepts = accepts;
  const acceptsRole = (role: RoleId, candidate: Candidate) => shapeAccepts[role](candidate) && freeRouteOf(candidate).allowed;
  const PALETTE_ROLES: RoleId[] = ["vision", "audio", "clip_ingest", "clip_ingest_strong", "project_automation", "advisor", "image_generation"];
  /** Why no role on this screen can take the model; null when at least one can. */
  const unassignableReason = (candidate: Candidate): string | null => {
    if (PALETTE_ROLES.some(role => acceptsRole(role, candidate))) return null;
    const free = freeRouteOf(candidate);
    if (!free.allowed) return free.reason ?? "このモデルはここでは選べません";
    if (candidate.imageGeneration && !candidate.chat) return "画像生成は Gemini の画像モデルだけを使えます";
    return "この画面の役割には使えません";
  };
  const current = dragged ?? picked;
  const acceptState = (role: RoleId) => current ? acceptsRole(role, current) : null;

  const fallbacks = roles?.roles.chat?.fallbacks ?? [];
  const allowPaidFallback = roles?.roles.chat?.allow_paid_fallback ?? false;
  const saveRoles = async (next: ModelRoles["roles"]) => {
    if (!roles || !canManage) return;
    try {
      setRoles(await modelRolesApi.put(roles.version, next));
      // The PUT result carries no billing classes; read them for the routes just saved.
      void loadRoles();
    } catch (error) {
      toast.error(describeSettingsSaveError(error, "役割の設定を保存できませんでした"));
      if (error instanceof ModelRolesConflictError) void loadRoles();
    }
  };
  const assign = (role: RoleId, candidate: Candidate) => {
    setPicked(null);
    setDragged(null);
    // The one gate for every entry point (tap + 「ここに設定」, drop, keyboard): nothing is saved for a model the role
    // cannot take, e.g. a paid-only or gated model where only a free route can be saved.
    if (!canManage || !acceptsRole(role, candidate)) {
      const reason = freeRouteOf(candidate).reason;
      toast.error(reason ?? "このモデルはこの役割に設定できません");
      return;
    }
    if (role === "vision" || role === "audio" || role === "clip_ingest" || role === "clip_ingest_strong") {
      setClassDrafts(prev => ({ ...prev, [role]: { ...prev[role], inherit: false, provider: candidate.provider, model: candidate.model, customModel: "", ...(role === "audio" ? { engine: "llm" as const } : {}) } }));
      requestSave(role);
    } else if (role === "project_automation") {
      setProjectAutomationDraft(prev => ({ ...prev, inherit: false, provider: candidate.provider, model: candidate.model, customModel: "" }));
      requestSave("project_automation");
    } else if (role === "advisor") {
      setCloudAdvisor(prev => ({ ...prev, provider: candidate.provider, model: candidate.model }));
      requestSave("advisor");
    } else if (role === "image_generation") {
      void saveRoles({ ...roles?.roles, image_generation: { primary: { kind: "llm", provider: candidate.provider, model: candidate.model } } });
    }
  };
  const inheritRoute = (role: "vision" | "audio" | "clip_ingest" | "clip_ingest_strong") => {
    setClassDrafts(prev => ({ ...prev, [role]: { ...prev[role], inherit: true, ...(role === "audio" ? { engine: "llm" as const } : {}) } }));
    requestSave(role);
  };

  /**
   * Whether the catalog says a model handles images / audio: "no" only when the provider reports the flag per model
   * (some model of it has it true), "unknown" when no flag can be trusted; the role then takes it with a note.
   */
  const mediaSupport = (provider: string, model: string, kind: "image" | "audio"): "yes" | "no" | "unknown" => {
    const models = catalog.get(provider)?.models ?? [];
    const value = models.find(option => option.id === model)?.media?.[kind];
    if (value === true) return "yes";
    return value === false && models.some(option => option.media?.[kind] === true) ? "no" : "unknown";
  };
  const MEDIA_NOTES = { image: { no: "画像を扱えないモデルです", unknown: "画像を扱えるか未確認" }, audio: { no: "音声を扱えないモデルです", unknown: "音声を扱えるか未確認" } } as const;
  const mediaNote = (provider: string, model: string, kind: "image" | "audio") => {
    const support = mediaSupport(provider, model, kind);
    return support === "yes" ? null : <span className="text-xs text-amber-700 dark:text-amber-300" data-media-note={kind}>{MEDIA_NOTES[kind][support]}</span>;
  };
  const chip = (provider: string, model: string) =>
    <RouteChip label={routeName(provider, model)} title={`${provider} / ${model}`} billing={llmBilling(provider, model)} quota={quotaOf(provider, model)} />;
  const inheritChip = <RouteChip label="会話と同じモデル" billing={null} />;
  const dragProps = (candidate: Candidate) => ({
    draggable: true,
    onDragStart: (event: DragEvent) => { event.dataTransfer.effectAllowed = "copy"; event.dataTransfer.setData("text/plain", `${candidate.provider}/${candidate.model}`); setDragged(candidate); },
    onDragEnd: () => setDragged(null),
  });

  const filtered = candidates.filter(candidate => !search.trim() || `${candidate.providerLabel} ${candidate.label} ${candidate.model}`.toLowerCase().includes(search.trim().toLowerCase()));
  // One route per role, shared by the row badges and the 「従量課金になる役割」 summary so they cannot disagree.
  const classRoute = (draft: { inherit?: boolean; provider: string; model: string; customModel: string }) =>
    draft.inherit || !draft.provider ? null : { provider: draft.provider, model: draft.customModel || draft.model };
  const visionRoute = classRoute(classDrafts.vision);
  const audioRoute = classDrafts.audio.engine === "speech_recognition" || classDrafts.audio.engine === "off" ? null : classRoute(classDrafts.audio);
  const clipRoute = classRoute(classDrafts.clip_ingest);
  const clipStrongRoute = classRoute(classDrafts.clip_ingest_strong);
  const automationRoute = classRoute(projectAutomationDraft);
  const imagePrimary = roles?.roles.image_generation?.primary;
  const imageRoute: ModelRoute = imagePrimary?.kind === "llm" ? imagePrimary : { kind: "llm", provider: "gemini", model: DEFAULT_IMAGE_MODEL };
  const imageBilling = routeBilling(imageRoute);
  const advisorBilling = advisorBillingClass(cloudAdvisor, billing);
  const firstPaidFallback = fallbacks.findIndex(route => routeBilling(route) === "paid");
  const routeIsPaid = (route: { provider: string; model: string } | null) => Boolean(route && llmBilling(route.provider, route.model) === "paid");
  const paidRoles = [
    chatBilling === "paid" ? "会話" : null,
    rolesLoaded && allowPaidFallback && firstPaidFallback >= 0 ? "会話の予備" : null,
    ...GLOBAL_ROUTE_ROLES.map(role => rolesLoaded && (roles?.roles[role]?.routes ?? []).some(route => routeBilling(route) === "paid") ? WORK_ROLE_LABELS[role] : null),
    settingsLoaded && routeIsPaid(visionRoute) ? "画像認識" : null,
    settingsLoaded && routeIsPaid(audioRoute) ? "音声認識" : null,
    settingsLoaded && routeIsPaid(clipRoute) ? "サイト解析（軽量）" : null,
    settingsLoaded && routeIsPaid(clipStrongRoute) ? "サイト解析（高精度）" : null,
    settingsLoaded && routeIsPaid(automationRoute) ? "Project 自動化" : null,
    settingsLoaded && advisorBilling === "paid" ? "相談" : null,
    rolesLoaded && imageBilling === "paid" ? "画像生成" : null,
  ].filter(Boolean);
  const unknownRoles = [
    chatBilling === null ? "会話" : null,
    rolesLoaded ? null : "コード・レビュー・調査・要約・会話タイトル・画像生成",
    settingsLoaded ? null : "画像認識・音声認識・サイト解析・Project 自動化・相談",
  ].filter(Boolean);

  return <div className="space-y-3" data-testid="llm-model-roles">
    <p className="text-sm text-muted-foreground">会話と仕事のモデルはエージェント編成で決めます</p>
    <section aria-label="無料枠と課金" className="rounded-lg border bg-card p-3 text-xs">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
        {canManage ? <span className="font-semibold">無料枠</span> : null}
        {sortQuotaPools(quotaPools, poolNames).filter(pool => typeof pool.available === "number").slice(0, 8).map(pool => <span key={pool.id} className={cn("whitespace-nowrap", pool.stop_reason && "text-destructive")} title={pool.id} data-quota-pool={pool.id}>
          {poolNames.get(pool.id) ?? <RawId>{pool.id}</RawId>} {quotaPoolAmount(pool)}{pool.metric_type === "usd" && !pool.stop_reason && credentialProvider(pool) === "gemini" ? "（ローカル台帳。Google の実クレジットは未確認）" : ""}
        </span>)}
        {canManage && !quotaPools.length && !quotaError && <span className="text-muted-foreground">Free Team の残量を確認中</span>}
        {canManage && quotaError && <span role="alert" className="text-destructive">{quotaError}</span>}
        {canManage && <Button size="xs" variant="outline" onClick={() => requestFreeTeamDialog()}>Free Team設定</Button>}
      </div>
      <p className="mt-1">{paidRoles.length ? <>従量課金になる役割: <span className="font-medium text-amber-700 dark:text-amber-300">{paidRoles.join("、")}</span></> : unknownRoles.length ? null : <span className="text-muted-foreground">従量課金で動く役割はありません。</span>}</p>
      {unknownRoles.length ? <p className="mt-1 text-muted-foreground" role="status">課金を確認できない役割: {unknownRoles.join("、")}（設定を読み込めていません）</p> : null}
    </section>

    <div className={cn("grid min-w-0 items-start gap-3", canManage && "lg:grid-cols-[16rem_minmax(0,1fr)]")}>
      {/* The model list is only for assigning; users who cannot change roles see the current assignments only. */}
      {canManage ? <aside aria-label="モデル一覧" className="order-last min-w-0 rounded-lg border bg-card p-2 lg:order-none lg:sticky lg:top-2">
        <label className="relative block"><Search className="absolute left-2 top-2 size-3.5 text-muted-foreground" /><Input value={search} onChange={event => setSearch(event.target.value)} placeholder="モデルを検索" aria-label="モデルを検索" className="h-7 pl-7 text-xs" /></label>
        <p className="mt-1 px-1 text-xs text-muted-foreground">役割の行へドラッグします。タップで選んでから「ここに設定」でも割り当てられます。置ける役割の行だけが明るくなります。</p>
        <div className="mt-2 max-h-[min(60vh,20rem)] space-y-3 overflow-y-auto lg:max-h-[60vh]">
          {PALETTE_SECTIONS.map(section => {
            const sectionItems = filtered.filter(section.includes);
            if (!sectionItems.length) return null;
            return <section key={section.id} aria-label={section.label} data-palette-section={section.id}>
              <p className="px-1 text-xs font-semibold">{section.label}</p>
              {ROUTE_DISPLAY_ORDER.map(group => {
                const classItems = sectionItems.filter(candidate => paletteClass(candidate).id === group);
                if (!classItems.length) return null;
                // Groups (提供元 · 区分) always show; each lists its first few models and opens the rest on request.
                const providers = [...new Set(classItems.map(candidate => candidate.provider))];
                return <div key={group} className="mt-1">
                  <p className="px-1 text-xs font-semibold text-muted-foreground">{paletteClass(classItems[0]).label}</p>
                  {providers.map(providerId => {
                    const items = classItems.filter(candidate => candidate.provider === providerId);
                    const labelCounts = new Map<string, number>();
                    for (const item of items) labelCounts.set(item.label, (labelCounts.get(item.label) ?? 0) + 1);
                    const groupKey = `${section.id}/${group}/${providerId}`;
                    const open = openGroups.has(groupKey) || Boolean(search.trim());
                    const shown = open ? items : items.slice(0, PALETTE_GROUP_PREVIEW);
                    return <div key={groupKey} className="mt-1" data-palette-group={groupKey}>
                      <p className="px-1 text-xs text-muted-foreground"><ProviderMark id={providerId} label={items[0].providerLabel} className="size-4 inline-grid align-middle mr-1" />{items[0].providerLabel}（{items.length}）</p>
                      <ul className="mt-0.5 space-y-1">{shown.map(candidate => {
                        const selected = picked?.provider === candidate.provider && picked.model === candidate.model;
                        const blocked = unassignableReason(candidate);
                        return <li key={`${candidate.provider}/${candidate.model}`}>
                          <button type="button" {...(blocked ? {} : dragProps(candidate))} disabled={Boolean(blocked)} aria-disabled={Boolean(blocked)}
                            onClick={() => { if (!blocked) setPicked(selected ? null : candidate); }} aria-pressed={selected}
                            aria-describedby={blocked ? `${groupKey}-${candidate.model}-reason` : undefined}
                            className={cn("flex w-full min-w-0 flex-col rounded-md border px-2 py-1 text-left text-xs", blocked ? "cursor-not-allowed opacity-60" : "cursor-grab hover:bg-muted/60", selected && "border-primary bg-primary/10")}
                            data-model-chip={`${candidate.provider}/${candidate.model}`}>
                            <span className="flex w-full min-w-0 items-center gap-1.5">
                              {blocked ? null : <GripVertical className="size-3 shrink-0 text-muted-foreground" />}
                              <ProviderMark id={candidate.provider} label={candidate.providerLabel} className="size-4" /><span className="min-w-0 flex-1"><span className="block truncate">{candidate.label}</span>{(labelCounts.get(candidate.label) ?? 0) > 1 ? <>{" "}<span className="block break-all font-mono text-xs text-muted-foreground">{candidate.model}</span></> : null}</span>
                              {quotaOf(candidate.provider, candidate.model) ? <span className="shrink-0 whitespace-nowrap text-xs text-emerald-700 dark:text-emerald-300">{quotaOf(candidate.provider, candidate.model)}</span> : null}
                            </span>
                            {blocked ? <span id={`${groupKey}-${candidate.model}-reason`} className="text-xs text-muted-foreground">{blocked}</span> : null}
                          </button>
                        </li>;
                      })}</ul>
                      {items.length > PALETTE_GROUP_PREVIEW && !search.trim()
                        ? <button type="button" className="mt-0.5 px-1 text-xs text-primary underline" aria-expanded={open}
                          onClick={() => setOpenGroups(prev => { const next = new Set(prev); if (next.has(groupKey)) next.delete(groupKey); else next.add(groupKey); return next; })}>
                          {open ? "閉じる" : `さらに ${items.length - PALETTE_GROUP_PREVIEW} 件（検索で絞り込めます）`}
                        </button>
                        : null}
                    </div>;
                  })}
                </div>;
              })}
            </section>;
          })}
        </div>
      </aside> : null}

      <div className="min-w-0 space-y-2">
        {rolesError ? <p role="alert" className="text-xs text-destructive">{rolesError}</p> : null}
        <ul className="divide-y rounded-lg border bg-card" aria-label="役割 → モデル">
          <li className={cn("grid min-w-0 gap-2 p-3", ROLE_GRID)} data-role-row="会話">
            <span className="text-sm font-semibold">会話</span>
            <div className="flex min-w-0 flex-wrap items-center gap-1.5">{chatLoaded
                ? <RouteChip label={routeName(chatProvider, selectedModelId)} title={`${chatProvider} / ${selectedModelId}`} billing={chatBilling} quota={quotaOf(chatProvider, selectedModelId)}>{chatBilling === null ? <span className="text-xs text-muted-foreground">{mainBilling === "loading" ? "課金を確認中" : "課金を読み込めませんでした"}</span> : null}</RouteChip>
                : <UnloadedChip failed={Boolean(state.catalogError)} />}
              {fallbacks.map((route, index) => <span key={`${routeLabel(route)}-${index}`} className="inline-flex min-w-0 max-w-full items-center gap-1">
                {index === firstPaidFallback && !allowPaidFallback ? <span className="whitespace-nowrap">ここで停止 ▸</span> : null}
                <RouteChip label={chipLabel(route)} title={chipTitle(route)} billing={routeBilling(route)} quota={route.kind === "llm" && route.billing !== "paid" ? quotaOf(route.provider, route.model) : null} muted={!allowPaidFallback && firstPaidFallback >= 0 && index >= firstPaidFallback} />
              </span>)}
            </div>
            <CompositionLink selection="chat" canManage={canManage} />
          </li>
          {GLOBAL_ROUTE_ROLES.map(role => {
            const routes = roles?.roles[role]?.routes ?? [];
            return <li key={role} className={cn("grid min-w-0 gap-2 p-3", ROLE_GRID)} data-role-row={WORK_ROLE_LABELS[role]}>
              <span className="text-sm font-semibold">{WORK_ROLE_LABELS[role]}<HelpPopover label={WORK_ROLE_LABELS[role]}>{WORK_ROLE_HELP[role]}</HelpPopover></span>
              <div className="flex min-w-0 flex-wrap gap-1">{!rolesLoaded ? <UnloadedChip failed={Boolean(rolesError)} /> : routes.length ? routes.map((route, index) => <RouteChip key={`${routeLabel(route)}-${index}`} label={chipLabel(route)} title={chipTitle(route)} billing={routeBilling(route)} quota={route.kind === "llm" && route.billing !== "paid" ? quotaOf(route.provider, route.model) : null} />) : role === "title" ? <RouteChip label="その会話で答えたモデル" billing={null} /> : inheritChip}</div>
              <CompositionLink selection="fallback" canManage={canManage} />
            </li>;
          })}

          <RoleRow canManage={canManage} title="画像認識" help="Chat に添付された画像を読むモデルです。画像に対応したモデルだけを割り当てられます。"
            accepts={acceptState("vision")} active={Boolean(current)} assignable={Boolean(current && acceptsRole("vision", current))}
            onDrop={() => dragged && assign("vision", dragged)} onAssign={() => picked && assign("vision", picked)}
            primary={!settingsLoaded ? <UnloadedChip failed /> : visionRoute ? <>{chip(visionRoute.provider, visionRoute.model)}{mediaNote(visionRoute.provider, visionRoute.model, "image")}</> : inheritChip}
            controls={<>
              {canManage && !classDrafts.vision.inherit ? <Button type="button" size="xs" variant="ghost" onClick={() => inheritRoute("vision")}>会話と同じに</Button> : null}
              <Choice disabled={!canManage || !settingsLoaded} label="画像の送信" value={imageMode} onChange={value => { setImageMode(value as typeof imageMode); requestSave("vision"); }}
                choices={[{ value: "auto", label: "送信: 自動" }, { value: "always", label: "送信: 常に" }, { value: "off", label: "送信: しない" }]} />
            </>}
            onDetail={() => onOpenDetail({ section: "routing", tab: "vision" })} />

          <RoleRow canManage={canManage} title="音声認識" help="音声の文字起こしです。ローカルの音声認識、会話と同じモデル、音声に対応した別のモデル、のどれかを使います。"
            accepts={acceptState("audio")} active={Boolean(current)} assignable={Boolean(current && acceptsRole("audio", current))}
            onDrop={() => dragged && assign("audio", dragged)} onAssign={() => picked && assign("audio", picked)}
            primary={!settingsLoaded ? <UnloadedChip failed /> : classDrafts.audio.engine === "speech_recognition" ? <RouteChip label={speechName} title={`${speechEngine} / ${speechModel}`} billing={speechEngine === "gemini" ? llmBilling("gemini", speechModel) : "local"} /> : classDrafts.audio.engine === "off" ? <RouteChip label="オフ" billing={null} /> : audioRoute ? <>{chip(audioRoute.provider, audioRoute.model)}{mediaNote(audioRoute.provider, audioRoute.model, "audio")}</> : inheritChip}
            controls={<Choice disabled={!canManage || !settingsLoaded} label="音声認識の方式"
              value={classDrafts.audio.engine === "speech_recognition" ? "local" : classDrafts.audio.engine === "off" ? "off" : classDrafts.audio.inherit ? "inherit" : "model"}
              onChange={value => {
                if (value === "inherit") { inheritRoute("audio"); return; }
                if (value === "model") return;
                setClassDrafts(prev => ({ ...prev, audio: { ...prev.audio, engine: value === "local" ? "speech_recognition" : "off" } }));
                requestSave("audio");
              }}
              choices={[{ value: "local", label: "ローカルの音声認識" }, { value: "inherit", label: "会話と同じ" }, { value: "model", label: "別のモデル（ドロップ）" }, { value: "off", label: "オフ" }]} />}
            onDetail={() => onOpenDetail({ section: "routing", tab: "audio" })} />

          <RoleRow canManage={canManage} title="動画" help="動画の理解です。ローカルの Mage-VL を使います。起動やフレーム数などは「詳細」で設定します。"
            accepts={current ? false : null} active={false} assignable={false} onDrop={() => undefined} onAssign={() => undefined}
            primary={!settingsLoaded ? <UnloadedChip failed /> : (() => {
              const model = classDrafts.video.customModel || classDrafts.video.model || mageVl.model || "Mage-VL";
              return <RouteChip label={labelOf("mage_vl", model).model ?? model} title={`mage_vl / ${model}`} billing="local" muted={videoMode === "off"} />;
            })()}
            controls={<Choice disabled={!canManage || !settingsLoaded} label="動画の扱い" value={videoMode} onChange={value => { setVideoMode(value as typeof videoMode); requestSave("video"); }}
              choices={[{ value: "auto", label: "動画: 自動" }, { value: "off", label: "動画: オフ" }]} />}
            onDetail={() => onOpenDetail({ section: "routing", tab: "video" })} />

          <RoleRow canManage={canManage} title="サイト解析（軽量）" help="ローカルや低価格モデルに適しています。"
            accepts={acceptState("clip_ingest")} active={Boolean(current)} assignable={Boolean(current && acceptsRole("clip_ingest", current))}
            onDrop={() => dragged && assign("clip_ingest", dragged)} onAssign={() => picked && assign("clip_ingest", picked)}
            primary={!settingsLoaded ? <UnloadedChip failed /> : clipRoute ? chip(clipRoute.provider, clipRoute.model) : inheritChip}
            controls={canManage && !classDrafts.clip_ingest.inherit ? <Button type="button" size="xs" variant="ghost" onClick={() => inheritRoute("clip_ingest")}>会話と同じに</Button> : null}
            onDetail={() => onOpenDetail({ section: "routing", tab: "clip_ingest" })} />

          <RoleRow canManage={canManage} title="サイト解析（高精度）" help="GPT-5.6 などの高精度モデルに適しています。"
            accepts={acceptState("clip_ingest_strong")} active={Boolean(current)} assignable={Boolean(current && acceptsRole("clip_ingest_strong", current))}
            onDrop={() => dragged && assign("clip_ingest_strong", dragged)} onAssign={() => picked && assign("clip_ingest_strong", picked)}
            primary={!settingsLoaded ? <UnloadedChip failed /> : clipStrongRoute ? chip(clipStrongRoute.provider, clipStrongRoute.model) : <RouteChip label="軽量と同じ" billing={null} />}
            controls={canManage && !classDrafts.clip_ingest_strong.inherit ? <Button type="button" size="xs" variant="ghost" onClick={() => inheritRoute("clip_ingest_strong")}>軽量と同じに</Button> : null}
            onDetail={() => onOpenDetail({ section: "routing", tab: "clip_ingest_strong" })} />

          <RoleRow canManage={canManage} title="Project 自動化" help="Project の要約や進捗確認など、Project の自動処理に使うモデルです。"
            accepts={acceptState("project_automation")} active={Boolean(current)} assignable={Boolean(current && acceptsRole("project_automation", current))}
            onDrop={() => dragged && assign("project_automation", dragged)} onAssign={() => picked && assign("project_automation", picked)}
            primary={!settingsLoaded ? <UnloadedChip failed /> : automationRoute ? chip(automationRoute.provider, automationRoute.model) : inheritChip}
            controls={canManage && !projectAutomationDraft.inherit ? <Button type="button" size="xs" variant="ghost" onClick={() => { setProjectAutomationDraft(prev => ({ ...prev, inherit: true })); requestSave("project_automation"); }}>会話と同じに</Button> : null}
            onDetail={() => onOpenDetail({ section: "routing", tab: "project_automation" })} />

          <RoleRow canManage={canManage} title="相談" help="難しい判断のときに、別のモデルへ相談します（Cloud Advisor）。"
            accepts={acceptState("advisor")} active={Boolean(current)} assignable={Boolean(current && acceptsRole("advisor", current))}
            onDrop={() => dragged && assign("advisor", dragged)} onAssign={() => picked && assign("advisor", picked)}
            primary={!settingsLoaded ? <UnloadedChip failed /> : cloudAdvisor.provider === "chatgpt-web" ? <RouteChip label="Web ChatGPT" billing="subscription" muted={cloudAdvisor.mode === "disabled"} />
              : <RouteChip label={routeName(cloudAdvisor.provider ?? "openai", cloudAdvisor.model ?? "")} title={`${cloudAdvisor.provider ?? "openai"} / ${cloudAdvisor.model || "既定"}`} billing={advisorBilling} muted={!advisorBilling} />}
            controls={<Choice disabled={!canManage || !settingsLoaded} label="相談の使い方" value={cloudAdvisor.mode ?? "disabled"} onChange={value => { setCloudAdvisor(prev => ({ ...prev, mode: value as CloudAdvisorMode })); requestSave("advisor"); }}
              choices={[{ value: "disabled", label: "使わない" }, { value: "manual", label: "必要なときだけ" }, { value: "automatic", label: "自動" }]} />}
            onDetail={() => onOpenDetail({ section: "cloud" })} />

          <RoleRow canManage={canManage} title="画像生成" help="Chat の画像生成 tool が使うモデルです。Gemini の画像モデルだけを割り当てられます。"
            accepts={acceptState("image_generation")} active={Boolean(current)} assignable={Boolean(current && acceptsRole("image_generation", current))}
            onDrop={() => dragged && assign("image_generation", dragged)} onAssign={() => picked && assign("image_generation", picked)}
            primary={!rolesLoaded ? <UnloadedChip failed={Boolean(rolesError)} /> : imageRoute.kind === "llm" ? <RouteChip label={<>{routeName(imageRoute.provider, imageRoute.model)}{imagePrimary?.kind === "llm" ? "" : "（既定）"}</>} title={`${imageRoute.provider} / ${imageRoute.model}`} billing={imageBilling} quota={quotaOf(imageRoute.provider, imageRoute.model)} /> : null} />
        </ul>
        {savingRouting ? <p role="status" className="text-xs text-muted-foreground">保存中…</p> : null}
      </div>
    </div>
  </div>;
}

type CloudAdvisorMode = "disabled" | "manual" | "automatic";

function CompositionLink({ selection, canManage }: { selection: "chat" | "fallback"; canManage: boolean }) {
  const router = useRouter();
  if (!canManage) return null;
  // The composition page opens with the matching card (Chat の相談窓口 / 用途別の予備) selected.
  return <button type="button" className="border-0 bg-transparent p-0 text-xs text-primary underline" onClick={() => router.push(agentCompositionHref(selection))}>エージェント編成で変更 →</button>;
}
