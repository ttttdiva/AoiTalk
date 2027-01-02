"use client";

import { useCallback, useMemo, useState, type KeyboardEvent } from "react";
import {
  Activity,
  CheckCircle2,
  Mic,
  RefreshCcw,
  X,
  WifiOff,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { AgentRunTimeline } from "@/components/chat/agent-run-timeline";
import { WorkIntelligenceInspector } from "@/components/chat/work-intelligence-inspector";
import { ContextWindowDetails, isNumericMeasurement, resolveContextPercentage } from "@/components/chat/context-window-details";
import type { RelatedTaskSummary } from "@/components/chat/use-related-tasks";
import { ExecutionRecordSection } from "@/components/chat/execution-record-section";
import type {
  ContextSnapshot,
  ContextSnapshotBinding,
  ConversationMessage,
  ConversationSession,
} from "@/lib/chat-api";
import { resolveMainContextSnapshot } from "@/lib/chat-api";
import { normalizeVoiceRms } from "@/lib/voice-level";
import { useContextRailVoice } from "@/hooks/use-context-rail-voice";
import { CharacterAnimation } from "@/components/aoirig/character-animation";
import { useOptionalRuntimeContext } from "@/contexts/runtime-context";
import { useChatReaction } from '@/components/aoirig/use-chat-reaction';

export type RailTab = "context" | "execution";

const RAIL_TABS: { id: RailTab; label: string }[] = [
  { id: "context", label: "コンテキスト" },
  { id: "execution", label: "実行" },
];

function isRailTab(value: string | null): value is RailTab {
  return value === "context" || value === "execution";
}

function VoiceStatus({ enabled }: { enabled: boolean }) {
  const { connected, status, config, loading, error, refresh } =
    useContextRailVoice(enabled);
  const level = normalizeVoiceRms(status?.rms);

  const label = !connected
    ? "接続なし"
    : loading && !status
      ? "音声状態を確認中"
      : error && !status
        ? "音声状態を取得できません"
        : !status?.ready
          ? "音声入力を利用できません"
          : status.recording
            ? "録音中"
            : "入力待機";
  const tone = status?.recording
    ? "bg-red-500"
    : status?.ready
      ? "bg-primary"
      : "bg-muted-foreground/40";

  return (
    <section
      className="shrink-0 border-b border-border bg-surface-charcoal px-3 py-2"
      aria-label="音声入力ステータス"
      data-testid="chat-voice-status"
    >
      <div className="flex items-center justify-between gap-2">
        <div className="flex min-w-0 items-center gap-2">
          {connected ? (
            <Mic className="size-4 shrink-0 text-primary" aria-hidden="true" />
          ) : (
            <WifiOff className="size-4 shrink-0 text-muted-foreground" aria-hidden="true" />
          )}
          <span className="truncate text-xs font-medium">音声入力</span>
          <span className="truncate text-[11px] text-text-secondary">{label}</span>
        </div>
        {error && (
          <Button
            type="button"
            size="icon-sm"
            variant="ghost"
            className="size-6 shrink-0 text-text-secondary"
            onClick={() => void refresh()}
            aria-label="音声入力状態を再取得"
            title="再取得"
          >
            <RefreshCcw className="size-3" />
          </Button>
        )}
      </div>
      <div
        className="mt-1.5 h-1.5 w-full overflow-hidden rounded-full bg-surface-slate"
        role="meter"
        aria-label="音声入力レベル"
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={Math.round(level * 100)}
      >
        <div
          className={`h-full rounded-full transition-[width] duration-200 ease-out ${tone}`}
          style={{ width: `${Math.round(level * 100)}%` }}
        />
      </div>
      {(config?.engine || config?.model) && (
        <p className="mt-1 truncate text-[10px] text-text-secondary" title={[config.engine, config.model].filter(Boolean).join(" / ")}>
          ASR {[config.engine, config.model].filter(Boolean).join(" / ")}
        </p>
      )}
    </section>
  );
}

function RailCharacter({
  sessionId,
  generationKey,
  generationLive,
  messages,
  character,
}: {
  sessionId: string | null;
  generationKey?: string | null;
  generationLive?: boolean;
  messages?: ConversationMessage[];
  character?: string | null;
}) {
  const lastTurn = messages?.filter(message=>message.role==='user'||message.role==='assistant').at(-1);
  useChatReaction({session:sessionId??'new-chat',generation:generationKey,live:Boolean(generationLive),last:lastTurn},character);
  return <CharacterAnimation character={character} state={generationLive ? "thinking" : lastTurn?.role==='user' ? 'listening' : "idle"} />;
}

/** Context and execution; related items live in the conversation toolbar. */
export function ChatContextRail({
  sessionId,
  agentRunId,
  generationKey,
  generationStartedAt,
  activityMessage,
  generationLive,
  onClose,
  messages,
  currentSession,
  contextSnapshot,
  contextSnapshotStatus,
  contextBinding,
  persistent = false,
  variant = "chat",
  active = true,
  tabStorageKey = "aoitalk:chat-rail-tab",
}: {
  sessionId: string | null;
  agentRunId?: string | null;
  generationKey?: string | null;
  generationStartedAt?: string | null;
  activityMessage?: string | null;
  generationLive?: boolean;
  onTaskClick: (taskId: string) => void;
  onTasksChange?: (tasks: RelatedTaskSummary[]) => void;
  onClose?: () => void;
  messages?: ConversationMessage[];
  currentSession?: ConversationSession | null;
  projectName?: string | null;
  contextSnapshot?: ContextSnapshot | null;
  contextSnapshotStatus?: string;
  contextBinding?: ContextSnapshotBinding | null;
  persistent?: boolean;
  variant?: "chat" | "aoidots";
  /** False while the host panel is closed/hidden: no fetching or polling. */
  active?: boolean;
  tabStorageKey?: string;
}) {
  const runtime = useOptionalRuntimeContext();
  const character = runtime ? runtime.currentCharacter : currentSession?.character_name;
  const idPrefix = variant === "aoidots" ? "aoidots-context-rail" : "chat-context-rail";
  // First tab: what the user picked in this browser tab, else 実行 while
  // generating, else コンテキスト. Generation starting later never
  // switches the tab by itself.
  const [activeTab, setActiveTabState] = useState<RailTab>(() => {
    try {
      const stored = window.sessionStorage.getItem(tabStorageKey);
      if (isRailTab(stored)) return stored;
    } catch { /* storage unavailable */ }
    return generationLive ? "execution" : "context";
  });
  const setActiveTab = useCallback((tab: RailTab) => {
    setActiveTabState(tab);
    try {
      window.sessionStorage.setItem(tabStorageKey, tab);
    } catch { /* storage unavailable */ }
  }, [tabStorageKey]);
  const executionLive = Boolean(generationLive);
  const hasExecution = Boolean(generationLive || agentRunId);
  const inspectorBinding =
    contextBinding &&
    contextBinding.active_branch &&
    contextBinding.session_id === sessionId &&
    Boolean(contextBinding.message_id)
      ? contextBinding
      : null;

  const mainSnapshot = resolveMainContextSnapshot(contextSnapshot);
  const usagePercent = mainSnapshot && isNumericMeasurement(mainSnapshot.measurement)
    ? resolveContextPercentage(mainSnapshot)
    : null;

  const tabs = useMemo(
    () =>
      RAIL_TABS.map((tab) => {
        if (tab.id === "context") {
          return {
            ...tab,
            badge: usagePercent != null ? `${Math.round(usagePercent)}%` : null,
            badgeWarn: usagePercent != null && usagePercent >= 80,
            description: usagePercent != null ? `使用率 ${Math.round(usagePercent)}%` : null,
          };
        }
        return { ...tab, badge: executionLive ? "●" : null, badgeWarn: false, description: executionLive ? "実行中" : null };
      }),
    [executionLive, usagePercent],
  );
  const handleTabKeyDown = (event: KeyboardEvent<HTMLButtonElement>) => {
    if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
    event.preventDefault();
    const current = tabs.findIndex((tab) => tab.id === activeTab);
    const next = event.key === "Home" ? 0 : event.key === "End" ? tabs.length - 1 : (current + (event.key === "ArrowRight" ? 1 : -1) + tabs.length) % tabs.length;
    setActiveTab(tabs[next].id);
    document.getElementById(`${idPrefix}-tab-${tabs[next].id}`)?.focus();
  };

  return (
    <div
      className="flex min-h-0 flex-1 flex-col bg-surface-charcoal text-on-surface"
      data-testid="chat-context-rail"
      data-shell-workspace="chat"
      data-context-rail-variant={variant}
      data-context-rail-persistent={persistent ? "true" : "false"}
    >
      <div className="flex h-10 shrink-0 items-center justify-between border-b border-border-subtle px-3">
        <span className="text-sm font-semibold">会話の詳細</span>
        {onClose && !persistent && (
          <Button type="button" variant="ghost" size="icon-sm" aria-label="Context Railを閉じる" title="Context Railを閉じる" onClick={onClose}>
            <X className="size-3.5" />
          </Button>
        )}
      </div>

      {variant === "chat" ? (
        <>
          <VoiceStatus enabled={active} />
          <RailCharacter sessionId={sessionId} generationKey={generationKey} generationLive={generationLive} messages={messages} character={character} />
        </>
      ) : null}

      <div className="flex min-h-0 flex-1 flex-col">
        <div className="flex shrink-0 gap-1 border-b border-border p-1" role="tablist" aria-label="Context Rail表示切替">
          {tabs.map((tab) => {
            const selected = activeTab === tab.id;
            return (
              <button
                key={tab.id}
                id={`${idPrefix}-tab-${tab.id}`}
                type="button"
                role="tab"
                aria-label={tab.label}
                aria-selected={selected}
                aria-controls={`${idPrefix}-panel-${tab.id}`}
                aria-describedby={tab.description ? `${idPrefix}-tab-desc-${tab.id}` : undefined}
                tabIndex={selected ? 0 : -1}
                onClick={() => setActiveTab(tab.id)}
                onKeyDown={handleTabKeyDown}
                className={`relative flex min-w-0 flex-1 flex-col items-center justify-center gap-0.5 rounded px-1 py-1.5 text-xs font-medium transition-colors focus-visible:outline-2 focus-visible:outline-ring ${selected ? "bg-primary-container text-on-primary-container" : "text-text-secondary hover:bg-accent hover:text-on-surface"}`}
              >
                <span className="truncate">{tab.label}</span>
                {tab.badge != null && (
                  <span aria-hidden="true" className={`rounded-full px-1.5 font-mono text-[9px] ${tab.badgeWarn ? "bg-destructive/15 text-destructive" : "bg-primary/15 text-primary"}`}>{tab.badge}</span>
                )}
                {tab.description ? <span id={`${idPrefix}-tab-desc-${tab.id}`} className="sr-only">{tab.description}</span> : null}
              </button>
            );
          })}
        </div>

        <div className="min-h-0 flex-1 overflow-y-auto">
          <div id={`${idPrefix}-panel-context`} role="tabpanel" aria-labelledby={`${idPrefix}-tab-context`} hidden={activeTab !== "context"} className="min-h-full">
            <div className="px-3 py-3">
              <ContextWindowDetails snapshot={contextSnapshot} status={contextSnapshotStatus} />
            </div>
            {activeTab === "context" && (
              <WorkIntelligenceInspector
                inspector={inspectorBinding ? contextSnapshot?.inspector : null}
                capabilities={inspectorBinding ? contextSnapshot?.capabilities : null}
                binding={inspectorBinding}
                authorizedReferences={inspectorBinding ? contextSnapshot?.authorized_references : undefined}
              />
            )}
          </div>
          <div id={`${idPrefix}-panel-execution`} role="tabpanel" aria-labelledby={`${idPrefix}-tab-execution`} hidden={activeTab !== "execution"} className="min-h-full">
            <section className="border-b border-border-subtle px-3 py-3" data-testid="chat-generation-rail">
              <div className="mb-2 flex items-center justify-between gap-2 text-[11px]">
                <span className="flex items-center gap-1.5 font-semibold text-text-secondary"><Activity className="size-3.5 text-primary" aria-hidden="true" />実行ログ</span>
                <span className="inline-flex items-center gap-1 text-text-secondary"><span className={generationLive ? "size-1.5 motion-safe:animate-pulse rounded-full bg-primary" : "size-1.5 rounded-full bg-runtime-idle"} />{generationLive ? "実行中" : "待機"}</span>
              </div>
              {activeTab === "execution" && active && hasExecution ? (
                <AgentRunTimeline runId={agentRunId} live={generationLive} generationKey={generationKey} generationStartedAt={generationStartedAt} activityMessage={activityMessage} />
              ) : activeTab === "execution" ? (
                <p className="flex items-center gap-1.5 text-[11px] text-text-secondary"><CheckCircle2 className="size-3.5 text-primary" aria-hidden="true" />実行ログはありません</p>
              ) : null}
            </section>
            {activeTab === "execution" && <ExecutionRecordSection agentRunId={agentRunId} active={active} />}
          </div>
        </div>
      </div>
    </div>
  );
}
