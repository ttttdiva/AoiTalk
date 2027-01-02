"use client";

import "@/components/settings/settings-layout.css";

import {
  useState,
  useEffect,
  useCallback,
  useRef,
  Suspense,
  type ReactNode,
} from "react";
import useSWR from "swr";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { HelpPopover } from "@/components/ui/help-popover";
import { Badge } from "@/components/ui/badge";
import { Skeleton } from "@/components/ui/skeleton";
import { Separator } from "@/components/ui/separator";
import { Avatar, AvatarFallback, AvatarImage } from "@/components/ui/avatar";
import { LongTextEditor } from "@/components/editor/long-text-editor";
import { Button } from "@/components/ui/button";
import { useConfirm } from "@/hooks/use-confirm";
import {
  Bell,
  Bug,
  Keyboard,
  Loader2,
  Lock,
  MessageSquareText,
  Music,
  ShieldCheck,
  Smartphone,
  Sparkles,
} from "lucide-react";
import { LoginHistorySection } from "@/components/settings/login-history-section";
import { FeedbackSection } from "@/components/settings/feedback-section";
import { SkillsSection } from "@/components/settings/skills-section";
import { KnowledgeSourcesSection } from "@/components/settings/knowledge-sources-section";
import { ClipIngestTargetsSection } from "@/components/settings/clip-ingest-targets-section";
import { UserExportSection } from "@/components/settings/user-export-section";
import { SharedCharactersSection } from "@/components/settings/shared-characters-section";
import { CharactersSection } from "@/components/settings/characters-section";
import { McpSection } from "@/components/settings/mcp-section";
import { ProviderUsageGaugesSection } from "@/components/settings/provider-usage-gauges-section";
import { CostDashboardSection } from "@/components/settings/cost-dashboard-section";
import { UsageRecordDetail } from "@/components/settings/usage-record-detail";
import { MemorySection } from "@/components/settings/memory-section";
import { ComfyUISection } from "@/components/settings/comfyui-section";
import { SnippetsSection } from "@/components/settings/snippets-section";
import { GoogleCalendarSection } from "@/components/settings/google-calendar-section";
import { GoogleDriveHealthSection } from "@/components/settings/google-drive-health-section";
import { WebexSection } from "@/components/settings/webex-section";
import { RemoteServerSection } from "@/components/settings/remote-server-section";
import { UserManagementConsole } from "@/components/settings/user-management-console";
import { VerificationDataSettings } from "@/components/settings/VerificationDataSettings";
import { LlmModelSettingsRow } from "@/components/settings/llm-model-summary";
import { SearchSettingsSection } from "@/components/settings/search-settings-section";
import { BrowserAgentSettingsSection } from "@/components/settings/browser-agent-settings-section";
import { PcBridgeSettingsSection } from "@/components/settings/pc-bridge-settings-section";
import { SpotifySection } from "@/components/settings/spotify-section";
import { GptDotsSection } from "@/components/settings/gpt-dots-section";
import { AgentMapSettingsRow } from "@/components/settings/agent-map/agent-map-settings-row";
import { EditorSettingsSection } from "@/components/settings/editor-settings-section";
import { ChatBackgroundAnimationSettings } from "@/components/settings/chat-background-animation-settings";
import { FileTransferSettings } from "@/components/settings/file-transfer-settings";
import { PersonalDeadlineChatDraftSetting } from "@/components/settings/personal-deadline-chat-draft-setting";
import { YomiLinterSection } from "@/components/settings/yomi-linter-section";
import { Drama3RuntimeSettings } from "@/components/settings/drama3-runtime-settings";
import {
  SettingsDisclosure,
  SettingsSwitch,
  SettingsSwitchRow,
  SettingsToggleField,
} from "@/components/settings/settings-disclosure";
import {
  SettingsCategoryChips,
  SettingsCategoryNavigation,
  type SettingsCategoryId,
} from "@/components/settings/settings-category-navigation";
import {
  SETTINGS_CATEGORIES,
  getSettingsTarget,
  isSettingsCategoryId,
  type SettingsTargetId,
} from "@/components/settings/settings-target-registry";
import {
  SettingsCheckingPlaceholder,
  SettingsConnectingPanel,
  SettingsInlineNotice,
  SettingsReconnectingNotice,
  describeSettingsSaveError,
  useSettingsBackendConnection,
} from "@/components/settings/settings-connection";
import { CookieManagementSection } from "@/components/settings/cookie-management-section";
import { openSettingsTarget } from "@/components/settings/settings-target-navigation";
import {
  getSettingsScrollContainer,
  captureSettingsOuterScroll,
  pushSettingsCategoryHash,
  pushSettingsTargetHash,
  restoreSettingsOuterScroll,
  type SettingsOuterScrollSnapshot,
  type SettingsScrollBehavior,
} from "@/components/settings/settings-scroll-navigation";
import { getTaskNotificationsDefaultEnabled } from "@/lib/user-settings";
import { useUserSettings } from "@/contexts/user-settings-context";
import { useOptionalRuntimeContext } from "@/contexts/runtime-context";
import { serializeAudioPlayerSettings } from "@/lib/audio-player-settings";
import { useWorkspaceShellRegistration } from "@/components/layout/shell-context";
import { withBasePath } from "@/lib/base-path";
import { PetSettingsEntry } from "@/components/pets/pet-settings";
import {
  SettingsSearch,
  type SettingsSearchResult,
} from "@/components/settings/settings-search";

function requestSettingsFrame(callback: () => void): number {
  if (typeof window === "undefined") return -1;
  if (typeof window.requestAnimationFrame === "function") {
    return window.requestAnimationFrame(callback);
  }
  return window.setTimeout(callback, 0);
}

function cancelSettingsFrame(frame: number) {
  if (typeof window === "undefined" || frame < 0) return;
  if (typeof window.cancelAnimationFrame === "function") {
    window.cancelAnimationFrame(frame);
  } else {
    window.clearTimeout(frame);
  }
}

async function pyFetch<T = unknown>(
  path: string,
  init?: RequestInit,
): Promise<T> {
  const res = await fetch(`/api/python-proxy${path}`, {
    credentials: "include",
    headers: { "Content-Type": "application/json", ...init?.headers },
    ...init,
  });
  if (!res.ok) throw new Error(`API Error: ${res.status}`);
  return res.json();
}

async function apiFetch<T = unknown>(
  path: string,
  init?: RequestInit,
): Promise<T> {
  const res = await fetch(path, {
    credentials: "include",
    headers: { "Content-Type": "application/json", ...init?.headers },
    ...init,
  });
  if (!res.ok) {
    const detail = await res.json().catch(() => ({ detail: res.statusText }));
    throw new Error(detail.detail || res.statusText);
  }
  return res.json();
}

interface SettingsResponse {
  agents?: Record<string, { enabled: boolean; description?: string }>;
  [key: string]: unknown;
}

interface CrawlerInfo {
  name: string;
  status: string;
  type: string;
  is_alive: boolean;
  error?: string;
}

interface CrawlerStatusResponse {
  crawlers: CrawlerInfo[];
}

interface MobileCommand {
  id: string;
  label: string;
  hint?: string;
  icon?: string;
  accent?: string;
  requires_confirmation?: boolean;
}

interface MobileCommandsResponse {
  enabled: boolean;
  commands: MobileCommand[];
}

interface AuthStatus {
  authenticated: boolean;
  user?: {
    id: string;
    username: string;
    role: string | null;
    display_name: string | null;
    avatar_url: string | null;
    password_reset_required?: boolean | null;
    auth_source?: "local" | "ad" | "active_directory" | null;
    user_settings?: Record<string, unknown>;
  };
}

const AGENT_LABELS: Record<string, string> = {
  filesystem: "ファイル直接ツール",
  project_management: "プロジェクトDB直接ツール",
};

const AGENT_DESCRIPTIONS: Record<string, string> = {
  filesystem: "メインassistantがワークスペースの検索・読取・編集ツールを直接使う権限です。",
  project_management: "メインassistantが案件情報Docs・WBS・タスク系の直接ツールを使う権限です。",
};

const DEFAULT_SETTINGS_CATEGORY: SettingsCategoryId = "conversation";

/**
 * One settings category. Settings shows a single category at a time, but
 * every category stays mounted (hidden) so drafts survive switching and deep
 * links can open a target in another category immediately.
 */
function SettingsGroup({
  id,
  title,
  activeCategory,
  children,
}: {
  id: SettingsCategoryId;
  title: string;
  activeCategory: SettingsCategoryId;
  children: ReactNode;
}) {
  return (
    <section
      id={id}
      aria-label={title}
      hidden={id !== activeCategory}
      data-settings-group={id}
    >
      <div className="settings-section-stack">{children}</div>
    </section>
  );
}

type ItemFeedback = {
  target: string;
  kind: "success" | "error";
  message: string;
};

/** The result of a save, shown next to the control that made it. */
function ItemFeedbackLine({
  target,
  feedback,
}: {
  target: string;
  feedback: ItemFeedback | null;
}) {
  if (!feedback || feedback.target !== target) return null;
  return (
    <SettingsInlineNotice tone={feedback.kind === "error" ? "error" : "success"}>
      {feedback.message}
    </SettingsInlineNotice>
  );
}

/**
 * Keeps a stable target around legacy section components that do not accept an
 * id prop yet. The frame also owns the section width while hash navigation can
 * still locate and open the first disclosure in the section.
 */
function SettingsTargetFrame({
  targetId,
  width = "standard",
  children,
}: {
  targetId: SettingsTargetId;
  width?: "standard" | "wide" | "full";
  children: ReactNode;
}) {
  return (
    <div
      data-settings-target={targetId}
      data-settings-target-frame={targetId}
      data-settings-width={width}
      className="min-w-0"
    >
      {children}
      <span
        data-settings-target-focus-anchor={targetId}
        tabIndex={-1}
        className="sr-only"
      />
    </div>
  );
}

function isVisibleSettingsTarget(
  targetId: string,
  isAdmin: boolean,
  options: { petAvailable?: boolean } = {},
) {
  const target = getSettingsTarget(targetId);
  if (!target || (target.adminOnly && !isAdmin)) return null;
  if (target.capability === "entertainment" && options.petAvailable !== true) {
    return null;
  }
  return target;
}

function ToolPermissionsCard({
  loading,
  settings,
  error,
  onRetry,
  onToggle,
  feedback,
}: {
  loading: boolean;
  settings: SettingsResponse | null;
  error?: Error;
  onRetry?: () => void;
  onToggle: (agentKey: string, enabled: boolean) => void;
  feedback: ItemFeedback | null;
}) {
  const agents = settings?.agents;

  return (
    <SettingsDisclosure
      title="ツール権限"
      icon={<ShieldCheck className="size-4" />}
      id="tool-permissions-card"
      targetId="tool-permissions"
      summary={
        agents ? (
          <Badge variant="secondary">
            {Object.keys(AGENT_LABELS).filter((key) => agents[key]?.enabled === true).length} / {Object.keys(AGENT_LABELS).length} 許可
          </Badge>
        ) : undefined
      }
    >
        {loading ? (
          <div className="space-y-3">
            {Array.from({ length: 2 }).map((_, i) => (
              <Skeleton key={i} className="h-10 w-full rounded" />
            ))}
          </div>
        ) : agents ? (
          <div className="space-y-3">
            {Object.entries(AGENT_LABELS).map(([key, label]) => {
              const agent = agents[key];
              const enabled = agent?.enabled === true;
              return (
                <SettingsToggleField
                  key={key}
                  label={label}
                  description={agent?.description || AGENT_DESCRIPTIONS[key]}
                  checked={enabled}
                  onCheckedChange={(checked) => onToggle(key, checked)}
                />
              );
            })}
          </div>
        ) : (
          <SettingsInlineNotice
            action={error && onRetry ? { label: "再読み込み", onClick: onRetry } : undefined}
          >
            ツール権限を読み込めませんでした。
          </SettingsInlineNotice>
        )}
        <ItemFeedbackLine target="tool-permissions" feedback={feedback} />
    </SettingsDisclosure>
  );
}

function AudioPlayerSettingsCard() {
  const { audioPlayerSettings, patch } = useUserSettings();
  const [saving, setSaving] = useState(false);
  const [feedback, setFeedback] = useState<string | null>(null);
  const scopeLabel =
    audioPlayerSettings.playbackScope === "global_next"
      ? "フォルダ跨ぎ"
      : "同一フォルダ";
  const flags = [
    audioPlayerSettings.shuffle ? "シャッフル" : null,
    audioPlayerSettings.repeatOne ? "1曲リピート" : null,
  ].filter(Boolean);

  const save = async (patchValue: Partial<typeof audioPlayerSettings>) => {
    setSaving(true);
    setFeedback(null);
    try {
      const next = { ...audioPlayerSettings, ...patchValue };
      await patch({ audio_player: serializeAudioPlayerSettings(next) });
      setFeedback("保存しました。");
    } catch (error) {
      setFeedback(describeSettingsSaveError(error, "保存できませんでした。もう一度お試しください。"));
    } finally {
      setSaving(false);
    }
  };

  return (
    <SettingsDisclosure
      title="音楽プレイヤー"
      icon={<Music className="size-4" />}
      id="audio-player-card"
      targetId="audio-player"
      summary={
        <Badge variant="secondary">
          {flags.length > 0
            ? `${scopeLabel} / ${flags.join(" / ")}`
            : scopeLabel}
        </Badge>
      }
    >
      {feedback && <p role="status" className="text-xs text-muted-foreground">{feedback}</p>}
      <div className="space-y-2">
        <Label className="text-xs text-muted-foreground">再生範囲</Label>
        <div className="grid gap-2 sm:grid-cols-2">
          <Button
            type="button"
            variant={
              audioPlayerSettings.playbackScope === "folder_loop"
                ? "default"
                : "outline"
            }
            disabled={saving}
            onClick={() => save({ playbackScope: "folder_loop" })}
          >
            同じフォルダでループ
          </Button>
          <Button
            type="button"
            variant={
              audioPlayerSettings.playbackScope === "global_next"
                ? "default"
                : "outline"
            }
            disabled={saving}
            onClick={() => save({ playbackScope: "global_next" })}
          >
            フォルダを跨いで続ける
          </Button>
        </div>
      </div>
      <SettingsToggleField
        label="シャッフル"
        description="次曲を再生範囲内からランダムに選びます。"
        checked={audioPlayerSettings.shuffle}
        disabled={saving}
        onCheckedChange={(checked) => save({ shuffle: checked })}
      />
      <SettingsToggleField
        label="1曲リピート"
        description="曲終了時に同じ曲をもう一度再生します。"
        checked={audioPlayerSettings.repeatOne}
        disabled={saving}
        onCheckedChange={(checked) => save({ repeatOne: checked })}
      />
    </SettingsDisclosure>
  );
}

// SWR共通オプション。取得タイミングは従来どおり呼び出し側（fetchAll / fetchCrawlers /
// 各操作後）で駆動するため、自動 revalidation は全て無効化する。
const SETTINGS_SWR_OPTIONS = {
  revalidateOnMount: false,
  revalidateOnFocus: false,
  revalidateOnReconnect: false,
  revalidateIfStale: false,
  keepPreviousData: true,
  dedupingInterval: 0,
} as const;

/** Calm retry pace for the account read (the connection probe retries at 1-5s while the backend starts). */
const AUTH_RETRY_DELAYS_MS = [2_000, 3_000, 5_000, 10_000] as const;

export default function SettingsPage() {
  const confirm = useConfirm();
  const runtime = useOptionalRuntimeContext();
  // RuntimeProvider starts with an unresolved feature snapshot. Keep a direct
  // pet deep link intact until that capability is known, otherwise a valid
  // Personal pet link would be discarded before the provider mounts it.
  const petCapabilityPending = runtime !== null && runtime.runtimeFeatures === null;
  const petAvailable =
    runtime?.runtimeFeatures?.application_features?.entertainment === true;
  const [loading, setLoading] = useState(true);
  // One page-wide answer to "is the backend up?". Until it has answered once,
  // the sections stay unmounted, so a backend that is still starting shows a
  // single calm state instead of every section reporting the same failure.
  const connection = useSettingsBackendConnection();
  const backendSeen = connection === "connected" || connection === "reconnecting";
  const [currentUser, setCurrentUser] = useState<AuthStatus["user"] | null>(
    null,
  );
  const [authStatusLoaded, setAuthStatusLoaded] = useState(false);
  // The account read failed (backend still starting, or briefly gone): retried on its own, see below.
  const [authFailed, setAuthFailed] = useState(false);
  const [authRetryTick, setAuthRetryTick] = useState(0);
  const isAdmin = currentUser?.role === "admin";
  const isActiveDirectoryUser =
    currentUser?.auth_source === "ad" ||
    currentUser?.auth_source === "active_directory";
  // 独立したサーバー状態（settings / mobileCommands / crawlers）は SWR で管理する。
  // currentUser は編集ドラフトの初期値を供給し、各保存操作で楽観的に patch される
  // ハイブリッド状態のため従来の useState のまま扱う。
  const { data: settings = null, error: settingsError, mutate: mutateSettings } = useSWR<SettingsResponse | null>(
    "settings/page-settings",
    async () => {
      const raw = (await pyFetch<SettingsResponse>("/settings")) as Record<
        string,
        unknown
      >;
      return (raw.settings ?? raw) as SettingsResponse;
    },
    SETTINGS_SWR_OPTIONS,
  );
  // Mobile commands are an admin tool; read them only when their row is opened.
  const [mobileCommandsWanted, setMobileCommandsWanted] = useState(false);
  const { data: mobileCommands = null, error: mobileCommandsError, mutate: mutateMobileCommands } =
    useSWR<MobileCommandsResponse | null>(
      authStatusLoaded && isAdmin && backendSeen && mobileCommandsWanted
        ? "settings/mobile-commands"
        : null,
      async () => {
        return await pyFetch<MobileCommandsResponse>("/mobile/commands");
      },
      SETTINGS_SWR_OPTIONS,
    );
  const { data: crawlers = null, error: crawlersError, mutate: mutateCrawlers } = useSWR<
    CrawlerInfo[] | null
  >(
    "settings/crawler-status",
    async () => {
      return (await pyFetch<CrawlerStatusResponse>("/crawler/status")).crawlers;
    },
    SETTINGS_SWR_OPTIONS,
  );
  const [runningCommandId, setRunningCommandId] = useState<string | null>(null);

  const [currentPassword, setCurrentPassword] = useState("");
  const [newPassword, setNewPassword] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");
  const [passwordLoading, setPasswordLoading] = useState(false);
  const [passwordMessage, setPasswordMessage] = useState("");
  const [passwordError, setPasswordError] = useState("");

  const [restartShortcutEnabled, setRestartShortcutEnabled] = useState(false);
  const [
    taskNotificationsDefaultEnabled,
    setTaskNotificationsDefaultEnabled,
  ] = useState(true);
  const [taskNotificationMinutesBefore, setTaskNotificationMinutesBefore] =
    useState("5");
  const [taskNotificationSaving, setTaskNotificationSaving] = useState(false);
  const [customInstructions, setCustomInstructions] = useState("");
  const [customInstructionsSaving, setCustomInstructionsSaving] =
    useState(false);
  const [activeCategory, setActiveCategory] =
    useState<SettingsCategoryId>(DEFAULT_SETTINGS_CATEGORY);
  const categoryScrollFrameRef = useRef<number | null>(null);
  const directTargetFrameRef = useRef<number | null>(null);
  const navigationGenerationRef = useRef(0);
  const outerScrollSnapshotRef = useRef<SettingsOuterScrollSnapshot | null>(null);
  const outerScrollRestoreFrameRef = useRef<number | null>(null);
  const lastHashSyncKeyRef = useRef<string | null>(null);
  const [itemFeedback, setItemFeedback] = useState<ItemFeedback | null>(null);
  const showFeedback = useCallback(
    (target: string, kind: ItemFeedback["kind"], message: string) => {
      setItemFeedback({ target, kind, message });
    },
    [],
  );
  useEffect(() => {
    if (itemFeedback?.kind !== "success") return;
    const timer = window.setTimeout(() => setItemFeedback(null), 4_000);
    return () => window.clearTimeout(timer);
  }, [itemFeedback]);
  // Hash targets exist only once the sections are mounted.
  const contentReady = authStatusLoaded && backendSeen;

  /**
   * A category is shown on its own, so selecting one returns the content pane
   * to its top (one scroll, after the category has painted) and moves focus
   * to the page heading.
   */
  const cancelCategoryScroll = useCallback(() => {
    if (categoryScrollFrameRef.current !== null) {
      cancelSettingsFrame(categoryScrollFrameRef.current);
      categoryScrollFrameRef.current = null;
    }
  }, []);

  const scheduleCategoryScroll = useCallback(
    (category: SettingsCategoryId, behavior: SettingsScrollBehavior) => {
      if (typeof window === "undefined") return;
      cancelCategoryScroll();
      categoryScrollFrameRef.current = requestSettingsFrame(() => {
        categoryScrollFrameRef.current = null;
        const container = getSettingsScrollContainer();
        const group = document.querySelector<HTMLElement>(
          `[data-settings-page] [data-settings-group="${category}"]`,
        );
        if (!container || !group || !container.contains(group)) return;
        if (typeof container.scrollTo === "function") {
          container.scrollTo({ top: 0, behavior });
        } else {
          container.scrollTop = 0;
        }
        document
          .querySelector<HTMLElement>("[data-settings-category-heading]")
          ?.focus({ preventScroll: true });
      });
    },
    [cancelCategoryScroll],
  );

  useEffect(
    () => () => {
      cancelCategoryScroll();
      if (directTargetFrameRef.current !== null) {
        cancelSettingsFrame(directTargetFrameRef.current);
        directTargetFrameRef.current = null;
      }
    },
    [cancelCategoryScroll],
  );

  // Hash history traversal is handled by Settings' inner scroll container.
  // Keep the Shared Shell/document scroll owners out of the browser's native
  // fragment/session restoration path while this page is mounted.
  useEffect(() => {
    if (typeof window === "undefined" || typeof document === "undefined") return;
    const snapshot = captureSettingsOuterScroll();
    outerScrollSnapshotRef.current = snapshot;
    const settingsPathname = window.location.pathname;
    const previousRestoration = window.history.scrollRestoration;
    try {
      window.history.scrollRestoration = "manual";
    } catch {
      // Older embedded browsers may expose this as read-only.
    }

    const restore = () => {
      if (window.location.pathname !== settingsPathname) {
        if (outerScrollRestoreFrameRef.current !== null) {
          cancelSettingsFrame(outerScrollRestoreFrameRef.current);
          outerScrollRestoreFrameRef.current = null;
        }
        try {
          window.history.scrollRestoration = previousRestoration;
        } catch {
          // Ignore read-only history implementations.
        }
        return;
      }
      const current = outerScrollSnapshotRef.current;
      if (!current) return;
      restoreSettingsOuterScroll(current);
      if (outerScrollRestoreFrameRef.current !== null) {
        cancelSettingsFrame(outerScrollRestoreFrameRef.current);
      }
      outerScrollRestoreFrameRef.current = requestSettingsFrame(() => {
        outerScrollRestoreFrameRef.current = null;
        const latest = outerScrollSnapshotRef.current;
        if (latest) restoreSettingsOuterScroll(latest);
      });
    };

    restore();
    window.addEventListener("popstate", restore);
    window.addEventListener("hashchange", restore);
    return () => {
      window.removeEventListener("popstate", restore);
      window.removeEventListener("hashchange", restore);
      if (outerScrollRestoreFrameRef.current !== null) {
        cancelSettingsFrame(outerScrollRestoreFrameRef.current);
        outerScrollRestoreFrameRef.current = null;
      }
      outerScrollSnapshotRef.current = null;
      try {
        window.history.scrollRestoration = previousRestoration;
      } catch {
        // Ignore read-only history implementations.
      }
    };
  }, []);

  // authStatus は currentUser とドラフト初期値の供給のため直接取得する（Next 側の
  // API なので backend の起動を待たない）。
  const fetchAuthStatus = useCallback(async () => {
    try {
      const results = await Promise.allSettled([
        apiFetch<AuthStatus>("/api/auth/status"),
      ]);

      setAuthFailed(results[0].status === "rejected");
      if (results[0].status === "fulfilled" && results[0].value.authenticated) {
        const u = results[0].value.user || null;
        setCurrentUser(u);
        if (u?.user_settings) {
          setRestartShortcutEnabled(
            u.user_settings.restart_shortcut_enabled === true,
          );
          setTaskNotificationsDefaultEnabled(
            getTaskNotificationsDefaultEnabled(u.user_settings),
          );
          const minutes = u.user_settings.task_notification_minutes_before;
          setTaskNotificationMinutesBefore(
            typeof minutes === "number" || typeof minutes === "string"
              ? String(minutes)
              : "5",
          );
          setCustomInstructions(
            typeof u.user_settings.custom_instructions === "string"
              ? u.user_settings.custom_instructions
              : "",
          );
        }
      }
    } catch (err) {
      console.error("設定取得失敗:", err);
      setAuthFailed(true);
    } finally {
      setAuthStatusLoaded(true);
    }
  }, []);

  // settings は SWR fetcher が取得と失敗時フォールバックを担う。backend が初めて
  // 応答した時と、切れた接続が戻った時に読み直す。
  const previousConnectionRef = useRef(connection);
  useEffect(() => {
    const previous = previousConnectionRef.current;
    previousConnectionRef.current = connection;
    if (connection !== "connected") return;
    if (previous === "connected") return;
    let cancelled = false;
    void mutateSettings()
      .catch(() => undefined)
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [connection, mutateSettings]);

  useEffect(() => {
    if (!authStatusLoaded || !isAdmin || !backendSeen || !mobileCommandsWanted) return;
    void mutateMobileCommands();
  }, [authStatusLoaded, backendSeen, isAdmin, mobileCommandsWanted, mutateMobileCommands]);

  const fetchCrawlers = useCallback(async () => {
    // 取得前に一旦未取得状態（null）へ戻してから再取得する（従来挙動を維持）。
    try {
      await mutateCrawlers(null, { revalidate: false });
      await mutateCrawlers();
    } catch {
      // SWR exposes the error so the section can render stale/error + retry.
    }
  }, [mutateCrawlers]);

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- load the signed-in user after mount.
    void fetchAuthStatus();
  }, [fetchAuthStatus, authRetryTick]);

  // A failed account read never stays failed: retry at a calm pace, and at once when the backend answers
  // again (the same connection probe the rest of this page uses), so the account and the admin
  // categories appear without a reload.
  const authRetryCount = useRef(0);
  useEffect(() => {
    if (!authFailed) {
      authRetryCount.current = 0;
      return;
    }
    const delay = AUTH_RETRY_DELAYS_MS[Math.min(authRetryCount.current, AUTH_RETRY_DELAYS_MS.length - 1)];
    authRetryCount.current += 1;
    const timer = window.setTimeout(() => setAuthRetryTick((value) => value + 1), delay);
    return () => window.clearTimeout(timer);
  }, [authFailed, authRetryTick]);
  const previousAuthConnectionRef = useRef(connection);
  useEffect(() => {
    const previous = previousAuthConnectionRef.current;
    previousAuthConnectionRef.current = connection;
    if (connection === "connected" && previous !== "connected" && authFailed) {
      // eslint-disable-next-line react-hooks/set-state-in-effect -- the backend is back: read the account again.
      setAuthRetryTick((value) => value + 1);
    }
  }, [connection, authFailed]);

  // Hash links are the stable contract between the Settings category
  // navigation and section owners. Validate every incoming hash so an old or
  // unauthorized deep link never renders a blank page; direct targets also
  // open their disclosure and move keyboard focus to its trigger.
  useEffect(() => {
    const syncHash = () => {
      // Wait for auth resolution before the first hash movement.  Account is
      // public to authenticated users, but admin/support visibility is not;
      // deferring all initial movement prevents a pending→loaded transition
      // from scrolling the same target twice while still revalidating ACLs
      // once authStatusLoaded flips true.
      if (!contentReady) return;
      const rawHash = window.location.hash.replace(/^#/, "");
      // Only defer the capability-gated pet target. Other categories and
      // targets must keep their normal deep-link/ACL fallback even if the
      // runtime feature request is slow or unavailable.
      if (petCapabilityPending && rawHash === "pet") return;
      // Browsers commonly emit both popstate and hashchange when traversing
      // hash history.  Treat that pair as one navigation so the same section
      // cannot receive two smooth-scroll requests.
      const syncKey = `${rawHash}|${contentReady ? "loaded" : "pending"}|${isAdmin ? "admin" : "user"}`;
      if (lastHashSyncKeyRef.current === syncKey) return;
      lastHashSyncKeyRef.current = syncKey;
      cancelCategoryScroll();
      navigationGenerationRef.current += 1;
      if (directTargetFrameRef.current !== null) {
        cancelSettingsFrame(directTargetFrameRef.current);
        directTargetFrameRef.current = null;
      }
      if (!rawHash) {
        setActiveCategory(DEFAULT_SETTINGS_CATEGORY);
        return;
      }
      const target = isVisibleSettingsTarget(rawHash, isAdmin, { petAvailable });
      if (target) {
        setActiveCategory(target.category);
        if (target.openDisclosure === false) {
          scheduleCategoryScroll(target.category, "auto");
          return;
        }
        const generation = navigationGenerationRef.current;
        const targetHash = `#${target.targetId}`;
        if (window.location.hash !== targetHash) {
          window.history.replaceState(
            null,
            "",
            `${window.location.pathname}${window.location.search}${targetHash}`,
          );
        }
        let directTargetFrameRan = false;
        const directTargetFrame = requestSettingsFrame(() => {
          directTargetFrameRan = true;
          directTargetFrameRef.current = null;
          if (
            generation !== navigationGenerationRef.current ||
            window.location.hash !== targetHash
          ) {
            return;
          }
          openSettingsTarget(target.targetId, {
            isCurrent: () =>
              generation === navigationGenerationRef.current &&
              window.location.hash === targetHash,
          });
        });
        if (!directTargetFrameRan) {
          directTargetFrameRef.current = directTargetFrame;
        }
        return;
      }
      if (isSettingsCategoryId(rawHash)) {
        // Category registry ids are always valid except admin/support for a
        // non-admin user. Keep those paths safe and visibly recoverable.
        if ((rawHash === "admin" || rawHash === "support") && !isAdmin) {
          setActiveCategory(DEFAULT_SETTINGS_CATEGORY);
          window.history.replaceState(null, "", `${window.location.pathname}${window.location.search}`);
          scheduleCategoryScroll(DEFAULT_SETTINGS_CATEGORY, "auto");
          return;
        }
        setActiveCategory(rawHash);
        scheduleCategoryScroll(rawHash, "auto");
        return;
      }
      setActiveCategory(DEFAULT_SETTINGS_CATEGORY);
      window.history.replaceState(null, "", `${window.location.pathname}${window.location.search}`);
      scheduleCategoryScroll(DEFAULT_SETTINGS_CATEGORY, "auto");
    };
    syncHash();
    window.addEventListener("hashchange", syncHash);
    window.addEventListener("popstate", syncHash);
    return () => {
      window.removeEventListener("hashchange", syncHash);
      window.removeEventListener("popstate", syncHash);
    };
  }, [contentReady, cancelCategoryScroll, isAdmin, petAvailable, petCapabilityPending, scheduleCategoryScroll]);

  const handleCategorySelect = useCallback((category: SettingsCategoryId) => {
    setActiveCategory(category);
    cancelCategoryScroll();
    navigationGenerationRef.current += 1;
    if (directTargetFrameRef.current !== null) {
      cancelSettingsFrame(directTargetFrameRef.current);
      directTargetFrameRef.current = null;
    }
    // Category anchors keep their href for copy/link semantics, but prevent
    // native scrolling so this is the only history + scroll path.
    pushSettingsCategoryHash(category);
    if (!contentReady) return;
    lastHashSyncKeyRef.current = `${category}|${contentReady ? "loaded" : "pending"}|${isAdmin ? "admin" : "user"}`;
    scheduleCategoryScroll(category, "auto");
  }, [contentReady, cancelCategoryScroll, isAdmin, scheduleCategoryScroll]);

  const handleSearchSelect = useCallback(
    (result: SettingsSearchResult) => {
      if (result.type === "category") {
        handleCategorySelect(result.category.id);
        return;
      }

      const target = result.target;
      setActiveCategory(target.category);
      cancelCategoryScroll();
      navigationGenerationRef.current += 1;
      if (directTargetFrameRef.current !== null) {
        cancelSettingsFrame(directTargetFrameRef.current);
        directTargetFrameRef.current = null;
      }

      const targetHash = `#${target.targetId}`;
      pushSettingsTargetHash(target.targetId);
      const generation = navigationGenerationRef.current;
      lastHashSyncKeyRef.current = `${target.targetId}|${contentReady ? "loaded" : "pending"}|${isAdmin ? "admin" : "user"}`;
      let directTargetFrameRan = false;
      const directTargetFrame = requestSettingsFrame(() => {
        directTargetFrameRan = true;
        directTargetFrameRef.current = null;
        if (
          generation !== navigationGenerationRef.current ||
          window.location.hash !== targetHash
        ) {
          return;
        }
        openSettingsTarget(target.targetId, {
          isCurrent: () =>
            generation === navigationGenerationRef.current &&
            window.location.hash === targetHash,
        });
      });
      if (!directTargetFrameRan) directTargetFrameRef.current = directTargetFrame;
    },
    [contentReady, cancelCategoryScroll, handleCategorySelect, isAdmin],
  );

  const handleRunMobileCommand = useCallback(
    async (commandId: string, requiresConfirmation?: boolean) => {
      if (
        requiresConfirmation &&
        !(await confirm({
          description: `コマンド「${commandId}」を実行しますか？`,
        }))
      ) {
        return;
      }
      setRunningCommandId(commandId);
      try {
        await pyFetch("/mobile/commands/run", {
          method: "POST",
          body: JSON.stringify({ command_id: commandId }),
        });
        showFeedback("mobile-commands", "success", `「${commandId}」を実行しました。`);
      } catch (err) {
        console.error("コマンド実行失敗:", err);
        showFeedback(
          "mobile-commands",
          "error",
          describeSettingsSaveError(err, "実行できませんでした。もう一度お試しください。"),
        );
      } finally {
        setRunningCommandId(null);
      }
    },
    [confirm, showFeedback],
  );

  const handleAgentToggle = useCallback(
    async (agentKey: string, enabled: boolean) => {
      const settingKey =
        agentKey === "mcp" ? "mcp_enabled" : `agents.${agentKey}.enabled`;
      try {
        await pyFetch("/settings", {
          method: "PATCH",
          body: JSON.stringify({
            key: settingKey,
            value: enabled,
          }),
        });
        // 楽観的更新：保存成功後は再取得せずローカルキャッシュの agents を更新する。
        await mutateSettings((prev) => {
          if (!prev?.agents) return prev;
          return {
            ...prev,
            agents: {
              ...prev.agents,
              [agentKey]: { ...prev.agents[agentKey], enabled },
            },
          };
        }, { revalidate: false });
        showFeedback(agentKey === "mcp" ? "mcp" : "tool-permissions", "success", "保存しました。");
      } catch (err) {
        console.error("エージェント設定変更失敗:", err);
        showFeedback(
          agentKey === "mcp" ? "mcp" : "tool-permissions",
          "error",
          describeSettingsSaveError(err, "保存できませんでした。もう一度お試しください。"),
        );
      }
    },
    [mutateSettings, showFeedback],
  );

  const handleTaskNotificationMinutesSave = useCallback(async () => {
    const minutes = Number(taskNotificationMinutesBefore);
    if (!Number.isFinite(minutes) || minutes < 0) {
      showFeedback("task-notifications", "error", "通知時間は0以上の数値で入力してください。");
      return;
    }
    setTaskNotificationSaving(true);
    try {
      await apiFetch("/api/users/me/settings", {
        method: "PATCH",
        body: JSON.stringify({
          task_notification_minutes_before: Math.floor(minutes),
        }),
      });
      setCurrentUser((prev) =>
        prev
          ? {
              ...prev,
              user_settings: {
                ...(prev.user_settings || {}),
                task_notification_minutes_before: Math.floor(minutes),
              },
            }
          : prev,
      );
      setTaskNotificationMinutesBefore(String(Math.floor(minutes)));
      showFeedback("task-notifications", "success", "保存しました。");
    } catch (error) {
      showFeedback(
        "task-notifications",
        "error",
        describeSettingsSaveError(error, "保存できませんでした。もう一度お試しください。"),
      );
    } finally {
      setTaskNotificationSaving(false);
    }
  }, [showFeedback, taskNotificationMinutesBefore]);

  const handleTaskNotificationsDefaultToggle = useCallback(
    async (enabled: boolean) => {
      setTaskNotificationsDefaultEnabled(enabled);
      try {
        await apiFetch("/api/users/me/settings", {
          method: "PATCH",
          body: JSON.stringify({
            task_notifications_default_enabled: enabled,
          }),
        });
        setCurrentUser((prev) =>
          prev
            ? {
                ...prev,
                user_settings: {
                  ...(prev.user_settings || {}),
                  task_notifications_default_enabled: enabled,
                },
              }
            : prev,
        );
        showFeedback("task-notifications", "success", "保存しました。");
      } catch (error) {
        setTaskNotificationsDefaultEnabled(!enabled);
        showFeedback(
          "task-notifications",
          "error",
          describeSettingsSaveError(error, "保存できませんでした。もう一度お試しください。"),
        );
      }
    },
    [showFeedback],
  );

  const handleCustomInstructionsSave = useCallback(async () => {
    setCustomInstructionsSaving(true);
    try {
      await apiFetch("/api/users/me/settings", {
        method: "PATCH",
        body: JSON.stringify({
          custom_instructions: customInstructions.trim(),
        }),
      });
      setCurrentUser((prev) =>
        prev
          ? {
              ...prev,
              user_settings: {
                ...(prev.user_settings || {}),
                custom_instructions: customInstructions.trim(),
              },
            }
          : prev,
      );
      showFeedback("custom-instructions", "success", "保存しました。");
    } catch (error) {
      showFeedback(
        "custom-instructions",
        "error",
        describeSettingsSaveError(error, "保存できませんでした。入力内容はそのまま残っています。"),
      );
    } finally {
      setCustomInstructionsSaving(false);
    }
  }, [customInstructions, showFeedback]);

  const handleChangePassword = useCallback(async () => {
    setPasswordError("");
    setPasswordMessage("");

    if (!newPassword) {
      setPasswordError("新しいパスワードを入力してください");
      return;
    }
    if (newPassword.length < 6) {
      setPasswordError("新しいパスワードは6文字以上必要です");
      return;
    }
    if (newPassword !== confirmPassword) {
      setPasswordError("新しいパスワードが一致しません");
      return;
    }

    setPasswordLoading(true);
    try {
      await apiFetch("/api/auth/change-password", {
        method: "POST",
        body: JSON.stringify({
          current_password: currentPassword || undefined,
          new_password: newPassword,
        }),
      });
      setPasswordMessage("パスワードを変更しました");
      setCurrentPassword("");
      setNewPassword("");
      setConfirmPassword("");
    } catch (err) {
      setPasswordError(
        describeSettingsSaveError(err, "変更に失敗しました"),
      );
    } finally {
      setPasswordLoading(false);
    }
  }, [currentPassword, newPassword, confirmPassword]);

  const accountName =
    currentUser?.display_name?.trim() || currentUser?.username || "";
  const accountRole = isAdmin ? "管理者" : "利用者";
  const activeCategoryMeta =
    SETTINGS_CATEGORIES.find((category) => category.id === activeCategory) ??
    SETTINGS_CATEGORIES[0];

  const settingsNavigation = (
    <aside
      className="ao-workspace-nav-panel bg-surface-charcoal"
      data-shell-slot="workspace-navigation"
      data-workspace="settings"
    >
      <div className="min-h-0 flex-1 overflow-y-auto p-2">
        <a
          href="#account"
          onClick={(event) => {
            event.preventDefault();
            handleCategorySelect("account");
          }}
          className="flex min-h-14 items-center gap-2.5 rounded-sm px-2 py-2 transition-colors hover:bg-muted"
          data-settings-account-summary
        >
          <Avatar className="size-8">
            {currentUser?.avatar_url ? <AvatarImage src={withBasePath(currentUser.avatar_url)} alt="" /> : null}
            <AvatarFallback className="text-xs font-semibold">
              {(accountName || "?").slice(0, 1).toUpperCase()}
            </AvatarFallback>
          </Avatar>
          <span className="min-w-0">
            <span className="block truncate text-[13px] font-semibold">
              {accountName || "アカウント"}
            </span>
            <span className="block truncate text-[11px] text-muted-foreground">
              {currentUser ? `@${currentUser.username} ・ ${accountRole}` : authFailed ? "読み込めませんでした（自動で再試行します）" : "読み込み中…"}
            </span>
          </span>
        </a>
        <div className="mt-2 border-t border-border-subtle pt-3">
          <SettingsCategoryNavigation
            activeCategory={activeCategory}
            isAdmin={isAdmin}
            onSelect={handleCategorySelect}
          />
        </div>
      </div>
    </aside>
  );

  useWorkspaceShellRegistration({
    id: "settings-workspace",
    workspaceNavigation: settingsNavigation,
    desktopPersistent: true,
    priority: 30,
  });

  return (
    <div className="settings-page w-full min-w-0 px-3 pb-8 pt-3 md:px-5 md:pt-4" data-settings-page>
      <header className="settings-page-header">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="min-w-0">
            <h1
              tabIndex={-1}
              className="flex items-center gap-2 text-lg font-semibold tracking-tight outline-none"
              data-settings-category-heading
            >
              {activeCategoryMeta.label}
              <HelpPopover label={activeCategoryMeta.label}>{activeCategoryMeta.description}</HelpPopover>
            </h1>
          </div>
          <SettingsSearch
            isAdmin={isAdmin}
            petAvailable={petAvailable}
            onSelect={handleSearchSelect}
            className="w-full md:w-72 md:shrink-0"
          />
        </div>
        <SettingsCategoryChips
          activeCategory={activeCategory}
          isAdmin={isAdmin}
          onSelect={handleCategorySelect}
          className="settings-category-chips-frame mt-3 md:hidden"
        />
      </header>

      {connection === "reconnecting" && <SettingsReconnectingNotice />}

      {!backendSeen ? (
        connection === "checking" ? (
          <div className="settings-page-body">
            <SettingsCheckingPlaceholder />
          </div>
        ) : (
          <SettingsConnectingPanel />
        )
      ) : (
      <div className="settings-page-body">
      <SettingsGroup
        id="conversation"
        title="会話・AI応答"
        activeCategory={activeCategory}
      >
        <SettingsDisclosure
          title="会話カスタム指示"
          icon={<MessageSquareText className="size-4" />}
          id="custom-instructions-card"
          targetId="custom-instructions"
          summary={
            customInstructions.trim() ? (
              <Badge variant="secondary">設定済み</Badge>
            ) : undefined
          }
        >
          <div className="space-y-2">
            <div className="flex items-center gap-1">
              <Label htmlFor="custom-instructions" className="text-xs">
                すべての会話に追加するユーザー別指示
              </Label>
              <HelpPopover label="すべての会話に追加するユーザー別指示">
                LLMの会話プロンプトへ毎回追加されます。
              </HelpPopover>
            </div>
            <LongTextEditor
              id="custom-instructions"
              value={customInstructions}
              onChange={setCustomInstructions}
              minHeight={140}
              maxHeight={360}
              fontSize={12}
              placeholder="例: 返答は簡潔に。重要な判断は理由も書く。"
            />
            <div className="flex items-center justify-end gap-3">
              <ItemFeedbackLine target="custom-instructions" feedback={itemFeedback} />
              <Button
                size="sm"
                onClick={handleCustomInstructionsSave}
                disabled={customInstructionsSaving}
              >
                {customInstructionsSaving ? "保存中..." : "保存"}
              </Button>
            </div>
          </div>
        </SettingsDisclosure>
        <SettingsTargetFrame targetId="characters"><CharactersSection /></SettingsTargetFrame>
        <SettingsTargetFrame targetId="memory" width="wide"><MemorySection isAdmin={isAdmin} /></SettingsTargetFrame>
        <SettingsTargetFrame targetId="shared-characters"><SharedCharactersSection /></SettingsTargetFrame>
        {isAdmin && <SettingsTargetFrame targetId="agent-composition"><AgentMapSettingsRow /></SettingsTargetFrame>}
        <SettingsTargetFrame targetId="llm-model"><LlmModelSettingsRow /></SettingsTargetFrame>
      </SettingsGroup>

      <SettingsGroup
        id="tts-yomi"
        title="音声・読み"
        activeCategory={activeCategory}
      >
        <SettingsTargetFrame targetId="yomi-linter"><YomiLinterSection isAdmin={isAdmin} /></SettingsTargetFrame>
        <SettingsTargetFrame targetId="drama3-runtime"><Drama3RuntimeSettings isAdmin={isAdmin} /></SettingsTargetFrame>
      </SettingsGroup>

      <SettingsGroup
        id="appearance"
        title="表示・外観"
        activeCategory={activeCategory}
      >
        <SettingsTargetFrame targetId="chat-background-animation"><ChatBackgroundAnimationSettings /></SettingsTargetFrame>
        <SettingsTargetFrame targetId="editor-settings"><EditorSettingsSection /></SettingsTargetFrame>
        <SettingsTargetFrame targetId="audio-player"><AudioPlayerSettingsCard /></SettingsTargetFrame>
        <PetSettingsEntry />
      </SettingsGroup>

      <SettingsGroup
        id="input"
        title="入力・操作"
        activeCategory={activeCategory}
      >
        <SettingsTargetFrame targetId="snippets"><SnippetsSection /></SettingsTargetFrame>
        <SettingsTargetFrame targetId="file-transfer-compatibility"><FileTransferSettings /></SettingsTargetFrame>
        {currentUser?.role === "admin" && (
          <SettingsSwitchRow
            title="ショートカット"
            icon={<Keyboard className="size-4" />}
            id="restart-shortcut-card"
            targetId="restart-shortcut"
            help="Alt+Shift+R でバックエンドを即時再起動できるようにします。"
            control={
              <SettingsSwitch
                label="Alt+Shift+R でバックエンドを即時再起動"
                checked={restartShortcutEnabled}
                onCheckedChange={async (val) => {
                  setRestartShortcutEnabled(val);
                  try {
                    await apiFetch("/api/users/me/settings", {
                      method: "PATCH",
                      body: JSON.stringify({
                        restart_shortcut_enabled: val,
                      }),
                    });
                    showFeedback("restart-shortcut", "success", "保存しました。");
                  } catch (error) {
                    setRestartShortcutEnabled(!val);
                    showFeedback(
                      "restart-shortcut",
                      "error",
                      describeSettingsSaveError(error, "保存できませんでした。もう一度お試しください。"),
                    );
                  }
                }}
              />
            }
          >
            {itemFeedback?.target === "restart-shortcut" ? (
              <ItemFeedbackLine target="restart-shortcut" feedback={itemFeedback} />
            ) : null}
          </SettingsSwitchRow>
        )}
      </SettingsGroup>

      <SettingsGroup
        id="notifications"
        title="通知・予定"
        activeCategory={activeCategory}
      >
        <SettingsDisclosure
          title="タスク通知"
          icon={<Bell className="size-4" />}
          id="task-notifications"
          targetId="task-notifications"
          summary={
            <Badge variant="secondary">
              {taskNotificationsDefaultEnabled ? `ON・${String(currentUser?.user_settings?.task_notification_minutes_before ?? 5)}分前` : "OFF"}
            </Badge>
          }
        >
            <SettingsToggleField
              label="新規タスクの通知をデフォルトONにする"
              help="OFFにすると、新しく作るタスクは通知オフで開始します。"
              checked={taskNotificationsDefaultEnabled}
              onCheckedChange={(checked) => void handleTaskNotificationsDefaultToggle(checked)}
            />
            <div className="space-y-2">
              <div className="flex items-center gap-1">
                <Label htmlFor="task-notification-minutes" className="text-xs">
                  開始日時の何分前に通知するか
                </Label>
                <HelpPopover label="開始日時の何分前に通知するか">
                  個別タスクで通知オフにしていない場合の既定値です。
                </HelpPopover>
              </div>
              <div className="flex items-center gap-2">
                <Input
                  id="task-notification-minutes"
                  type="number"
                  min={0}
                  step={1}
                  value={taskNotificationMinutesBefore}
                  onChange={(e) =>
                    setTaskNotificationMinutesBefore(e.target.value)
                  }
                  className="h-8 w-28"
                />
                <Button
                  size="sm"
                  onClick={handleTaskNotificationMinutesSave}
                  disabled={
                    taskNotificationSaving ||
                    !Number.isFinite(Number(taskNotificationMinutesBefore)) ||
                    Number(taskNotificationMinutesBefore) < 0
                  }
                >
                  {taskNotificationSaving ? "保存中..." : "保存"}
                </Button>
              </div>
            </div>
            <ItemFeedbackLine target="task-notifications" feedback={itemFeedback} />
        </SettingsDisclosure>
        <SettingsTargetFrame targetId="google-calendar"><GoogleCalendarSection /></SettingsTargetFrame>
        <SettingsTargetFrame targetId="remote-server"><RemoteServerSection /></SettingsTargetFrame>
        <SettingsTargetFrame targetId="personal-deadline-chat-draft"><PersonalDeadlineChatDraftSetting isAdmin={isAdmin} /></SettingsTargetFrame>
      </SettingsGroup>

      <SettingsGroup
        id="knowledge"
        title="ナレッジ・検索"
        activeCategory={activeCategory}
      >
        <SettingsTargetFrame targetId="search-provider"><SearchSettingsSection isAdmin={isAdmin} /></SettingsTargetFrame>
        <SettingsTargetFrame targetId="knowledge-sources"><KnowledgeSourcesSection /></SettingsTargetFrame>
        <SettingsTargetFrame targetId="clip-ingest"><ClipIngestTargetsSection /></SettingsTargetFrame>
        <SettingsTargetFrame targetId="pc-bridge" width="wide"><PcBridgeSettingsSection isAdmin={isAdmin} /></SettingsTargetFrame>
        {isAdmin && <SettingsTargetFrame targetId="browser-agent"><BrowserAgentSettingsSection /></SettingsTargetFrame>}
        <SettingsDisclosure
          title="クローラーステータス"
          icon={<Bug className="size-4" />}
          id="crawler-status"
          targetId="crawler-status"
          summary={
            crawlers && crawlers.length > 0 ? (
              <Badge variant="secondary">{crawlers.length}件</Badge>
            ) : undefined
          }
        >
          <Button variant="outline" size="sm" onClick={fetchCrawlers}>
            更新
          </Button>
          {crawlersError ? (
            <SettingsInlineNotice
              action={{ label: "再読み込み", onClick: () => void fetchCrawlers() }}
            >
              クローラーの状態を読み込めませんでした。
            </SettingsInlineNotice>
          ) : crawlers === null ? (
            <div className="flex items-center gap-2 text-sm text-muted-foreground">
              必要な時に更新してください
            </div>
          ) : crawlers.length > 0 ? (
            <div className="space-y-3">
              {crawlers.map((crawler) => (
                <div key={crawler.name}>
                  <div className="flex items-center justify-between">
                    <div className="flex items-center gap-3">
                      <span
                        className={`inline-block size-2.5 rounded-full ${
                          crawler.is_alive
                            ? "bg-green-500 shadow-[0_0_6px_rgba(34,197,94,0.5)]"
                            : "bg-red-500 shadow-[0_0_6px_rgba(239,68,68,0.5)]"
                        }`}
                      />
                      <div>
                        <p className="text-sm font-medium">{crawler.name}</p>
                        <p className="text-xs text-muted-foreground">
                          {crawler.type} - {crawler.status}
                        </p>
                      </div>
                    </div>
                    <Badge variant={crawler.is_alive ? "default" : "secondary"}>
                      {crawler.is_alive ? "稼働中" : "停止"}
                    </Badge>
                  </div>
                  {crawler.error && (
                    <p className="mt-1 ml-5.5 text-xs text-destructive">
                      {crawler.error}
                    </p>
                  )}
                  <Separator className="mt-3" />
                </div>
              ))}
            </div>
          ) : (
            <p className="text-sm text-muted-foreground">
              クローラーは登録されていません
            </p>
          )}
        </SettingsDisclosure>
      </SettingsGroup>

      <SettingsGroup
        id="integrations"
        title="外部連携"
        activeCategory={activeCategory}
      >
        <div className="settings-integrations-grid" data-settings-integrations-grid>
          <SettingsTargetFrame targetId="webex"><WebexSection /></SettingsTargetFrame>
          <SettingsTargetFrame targetId="google-drive-health"><GoogleDriveHealthSection /></SettingsTargetFrame>
          <SettingsTargetFrame targetId="spotify"><SpotifySection /></SettingsTargetFrame>
          <SettingsTargetFrame targetId="comfyui"><ComfyUISection isAdmin={isAdmin} /></SettingsTargetFrame>
          <SettingsTargetFrame targetId="cookie-management"><CookieManagementSection /></SettingsTargetFrame>
          <SettingsTargetFrame targetId="mcp"><McpSection
              loading={loading}
              enabled={settings?.agents?.mcp?.enabled ?? null}
              onToggle={(enabled) => handleAgentToggle("mcp", enabled)}
            />{itemFeedback?.target === "mcp" && (
              <div className="px-3 pb-2.5"><ItemFeedbackLine target="mcp" feedback={itemFeedback} /></div>
            )}</SettingsTargetFrame>
          {isAdmin && <SettingsTargetFrame targetId="gpt-dots"><GptDotsSection /></SettingsTargetFrame>}
        </div>
      </SettingsGroup>

      <SettingsGroup
        id="tool-permissions"
        title="ツール権限・実行環境"
        activeCategory={activeCategory}
      >
        <ToolPermissionsCard
          loading={loading}
          settings={settings}
          error={settingsError}
          onRetry={() => void mutateSettings().catch(() => undefined)}
          onToggle={handleAgentToggle}
          feedback={itemFeedback}
        />
      </SettingsGroup>

      <SettingsGroup
        id="account"
        title="アカウント・セキュリティ"
        activeCategory={activeCategory}
      >
        <SettingsDisclosure
          title={isActiveDirectoryUser ? "Active Directory" : "パスワード変更"}
          icon={<Lock className="size-4" />}
          id="password"
          targetId="password"
        >
          {isActiveDirectoryUser ? (
            <div className="rounded-md border border-primary/30 bg-primary/5 p-3 text-sm">
              <p className="font-medium">Active Directory (AD自動生成)</p>
              <p className="mt-1 text-xs text-muted-foreground">
                このアカウントのパスワードとロック状態はActive Directoryで管理されます。
                AoiTalkからローカルパスワードの変更・再設定はできません。
              </p>
            </div>
          ) : (
            <>
              <div className="space-y-1">
                <Label className="text-xs">現在のパスワード</Label>
                <Input
                  type="password"
                  value={currentPassword}
                  onChange={(e) => setCurrentPassword(e.target.value)}
                  placeholder="現在のパスワード"
                  className="max-w-sm"
                />
              </div>
              <div className="space-y-1">
                <Label className="text-xs">新しいパスワード</Label>
                <Input
                  type="password"
                  value={newPassword}
                  onChange={(e) => setNewPassword(e.target.value)}
                  placeholder="6文字以上"
                  className="max-w-sm"
                />
              </div>
              <div className="space-y-1">
                <Label className="text-xs">新しいパスワード（確認）</Label>
                <Input
                  type="password"
                  value={confirmPassword}
                  onChange={(e) => setConfirmPassword(e.target.value)}
                  placeholder="もう一度入力"
                  className="max-w-sm"
                />
              </div>
              <Button
                size="sm"
                onClick={handleChangePassword}
                disabled={passwordLoading}
              >
                {passwordLoading && <Loader2 className="mr-1 size-3 animate-spin" />}
                変更
              </Button>
              {passwordMessage && (
                <p className="text-xs text-green-600 dark:text-green-400">
                  {passwordMessage}
                </p>
              )}
              {passwordError && (
                <p className="text-xs text-destructive">{passwordError}</p>
              )}
            </>
          )}
        </SettingsDisclosure>
        {currentUser && (<>
          <SettingsTargetFrame targetId="provider-usage-limits" width="wide"><ProviderUsageGaugesSection isAdmin={isAdmin} /></SettingsTargetFrame>
          <SettingsTargetFrame targetId="cost-dashboard" width="wide"><Suspense><UsageRecordDetail /></Suspense><CostDashboardSection isAdmin={currentUser.role === "admin"} /></SettingsTargetFrame>
        </>)}
        {isAdmin && currentUser && (
          <SettingsTargetFrame targetId="login-history" width="wide"><LoginHistorySection isAdmin /></SettingsTargetFrame>
        )}
      </SettingsGroup>

      {currentUser?.role === "admin" && (
        <SettingsGroup
          id="admin"
          title="管理・運用"
          activeCategory={activeCategory}
        >
          <SettingsTargetFrame targetId="user-management" width="wide"><UserManagementConsole currentUser={currentUser} /></SettingsTargetFrame>
          <SettingsTargetFrame targetId="user-export"><UserExportSection /></SettingsTargetFrame>
          <SettingsTargetFrame targetId="skills" width="wide"><SkillsSection /></SettingsTargetFrame>
          <SettingsTargetFrame targetId="verification-data"><VerificationDataSettings /></SettingsTargetFrame>
          <SettingsDisclosure
            title="モバイルコマンド"
            icon={<Smartphone className="size-4" />}
            id="mobile-commands"
            targetId="mobile-commands"
            onOpenChange={(open) => {
              if (open) setMobileCommandsWanted(true);
            }}
            summary={
              mobileCommands?.enabled && mobileCommands.commands.length > 0 ? (
                <Badge variant="secondary">
                  {mobileCommands.commands.length}件
                </Badge>
              ) : undefined
            }
          >
            <p className="text-xs text-muted-foreground">
              端末操作や外部スクリプトを起動するため、必要な時だけ開いて実行します。
            </p>
            {mobileCommandsError ? (
              <SettingsInlineNotice
                action={{ label: "再読み込み", onClick: () => void mutateMobileCommands().catch(() => undefined) }}
              >
                コマンドを読み込めませんでした。
              </SettingsInlineNotice>
            ) : mobileCommands ? (
              mobileCommands.enabled ? (
                mobileCommands.commands.length > 0 ? (
                  <div className="flex flex-wrap gap-2">
                    {mobileCommands.commands.map((cmd) => (
                      <Button
                        key={cmd.id}
                        variant="outline"
                        size="sm"
                        disabled={runningCommandId === cmd.id}
                        onClick={() =>
                          handleRunMobileCommand(cmd.id, cmd.requires_confirmation)
                        }
                        title={cmd.hint || undefined}
                      >
                        {runningCommandId === cmd.id ? (
                          <Loader2 className="mr-1 size-3 animate-spin" />
                        ) : cmd.icon === "sparkles" ? (
                          <Sparkles className="mr-1 size-3" />
                        ) : cmd.icon && !/^[a-z][a-z0-9_-]*$/i.test(cmd.icon) ? (
                          <span className="mr-1">{cmd.icon}</span>
                        ) : null}
                        {cmd.label}
                      </Button>
                    ))}
                  </div>
                ) : (
                  <p className="text-sm text-muted-foreground">
                    コマンドは登録されていません
                  </p>
                )
              ) : (
                <p className="text-sm text-muted-foreground">
                  モバイルコマンドは無効です
                </p>
              )
            ) : (
              <p className="text-sm text-muted-foreground">読み込み中…</p>
            )}
            <ItemFeedbackLine target="mobile-commands" feedback={itemFeedback} />
          </SettingsDisclosure>
        </SettingsGroup>
      )}

      {currentUser?.role === "admin" && (
        <SettingsGroup
          id="support"
          title="サポート"
          activeCategory={activeCategory}
        >
          <SettingsTargetFrame targetId="feedback"><FeedbackSection /></SettingsTargetFrame>
        </SettingsGroup>
      )}
      </div>
      )}
    </div>
  );
}
