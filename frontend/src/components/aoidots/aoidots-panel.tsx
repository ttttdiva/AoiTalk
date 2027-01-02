"use client";

import { Fragment, memo, useCallback, useEffect, useMemo, useState, type KeyboardEvent as ReactKeyboardEvent } from "react";
import { useRouter } from "next/navigation";
import { SlidersHorizontal, Cpu, Cable, BarChart3, Timer, Layers, Terminal, Bot, PanelLeft, PanelRight, Settings2, SquarePen, Workflow, X, CirclePlay, CirclePause, CircleAlert, ArrowLeft } from "lucide-react";
import { useControlPlane } from "@/lib/aoidots-control-plane";
import { AoiDotsChatModeSwitch } from "./aoidots-chat-mode-switch";
import { AoiDotsWorkspaceJobs, useWorkspaceHistory } from "./aoidots-workspace-jobs";
import { jobAttention, jobQueueGroups, AoiDotsWorkspaceLayout, type WorkspaceDialog, type WorkspaceCenterView } from "./aoidots-workspace-layout";
import { AoiDotsJobConversation } from "./aoidots-job-conversation";
import type { AoiDotsJobSummary, AoiDotsStateSnapshot } from "@/lib/aoidots-api";
import { ChatRelatedPopover } from "@/components/chat/chat-related-popover";
import { TaskDetailModal } from "@/components/tasks/task-detail-modal";
import { chatApi, type ConversationMessage } from "@/lib/chat-api";
import { useIsAdmin } from "@/hooks/use-is-admin";
import { useCurrentUserId } from "@/components/providers/swr-global-provider";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { AoiDotsPrioritySettings, type PrioritySection } from "./aoidots-priority-settings";
import { AoiDotsContextSettings } from "./aoidots-context-settings";
import { AoiDotsFastshSettings } from "./aoidots-fastsh-settings";
import { AoiDotsControlSettings, AoiDotsModeControl } from "./aoidots-control-settings";
import { AoiDotsExecutionTimeline } from "./aoidots-execution-timeline";
import { useAoiDots } from "./aoidots-context";
import {
  AoiDotsResidentView,
  type AoiDotsResidentHeader,
} from "./aoidots-resident-view";

const settingCategories = [
  { id: "basic", label: "基本設定", icon: SlidersHorizontal, group: "運用" },
  { id: "control", label: "制御モデル", icon: Cpu, group: "運用" },
  { id: "harness", label: "ハーネス管理", icon: Cable, group: "運用" },
  { id: "lifecycle", label: "モデル管理", icon: BarChart3, group: "評価" },
  { id: "priorities", label: "期間限定優先設定", icon: Timer, group: "評価" },
  { id: "context", label: "コンテキスト", icon: Layers, group: "実行" },
  { id: "fastsh", label: "fastsh", icon: Terminal, group: "実行" },
] as const;
type SettingsCategory = typeof settingCategories[number]["id"];
/** ナビ右端の短い状態。既に取得している制御プレーンの値だけを使い、ナビのための追加取得はしない。 */
function useCategoryStatus(enabled: boolean): Partial<Record<SettingsCategory, { text: string; warn?: boolean }>> {
  const { data } = useControlPlane(enabled);
  if (!data) return {};
  const paused = Array.isArray(data.pausable_harnesses) && Array.isArray(data.paused_harnesses)
    ? data.pausable_harnesses.filter(id => data.paused_harnesses!.includes(id)).length : null;
  return {
    basic: { text: data.mode === "local" ? "ローカル" : "クラウド" },
    ...(paused ? { harness: { text: "停止 " + paused, warn: true } } : {}),
  };
}
const SETTINGS_NAV = 'nav[aria-label="AoiDots 設定カテゴリ"]';
/**
 * Esc で設定（またはパネル）を閉じてよい位置か。設定の入力中・編集中の欄では閉じない。
 * ワークスペースの設定本文（表のセル・編集欄など）でも閉じず、カテゴリのナビ上でだけ従来どおり閉じる。
 */
export function escapeClosesPanel(target: Node): boolean {
  const element = target instanceof Element ? target : target.parentElement;
  const settings = element?.closest("#aoidots-settings-panel");
  if (!element || !settings) return true;
  if (element.closest('input, textarea, select, [contenteditable=""], [contenteditable="true"], [role="combobox"], [role="spinbutton"]')) return false;
  if (settings.querySelector(SETTINGS_NAV) && !element.closest(SETTINGS_NAV)) return false;
  return true;
}

const WorkspaceSettings = memo(function WorkspaceSettings({ workspace, visible, onBack }: { workspace: boolean; visible: boolean; onBack?: () => void }) {
  const [category, setCategory] = useState<SettingsCategory>("lifecycle");
  const [visited, setVisited] = useState<SettingsCategory[]>(["lifecycle"]);
  const [lastPriority, setLastPriority] = useState<PrioritySection>("lifecycle");
  const selectCategory = (next: SettingsCategory) => {
    setCategory(next);
    if (next === "lifecycle" || next === "priorities") setLastPriority(next);
    setVisited(current => current.includes(next) ? current : [...current, next]);
  };
  const status = useCategoryStatus(workspace && visible);
  const priority = category === "lifecycle" || category === "priorities";
  const control = category === "control" || category === "harness";
  const visitedPriority = visited.some(id => id === "lifecycle" || id === "priorities");
  const visitedControl = visited.some(id => id === "control" || id === "harness");
  const width = category === "lifecycle" ? "max-w-[53.125rem]" : category === "priorities" ? "max-w-[100rem]" : category === "harness" ? "max-w-4xl" : "max-w-3xl";
  return <div className={workspace ? "flex min-h-0 min-w-0 flex-1 flex-col lg:flex-row" : "min-w-0 overflow-auto"}>
    {workspace && <nav aria-label="AoiDots 設定カテゴリ" className="flex shrink-0 items-center gap-1 overflow-x-auto border-b border-border-subtle bg-sidebar p-2 lg:w-56 lg:flex-col lg:items-stretch lg:gap-0.5 lg:overflow-y-auto lg:border-b-0 lg:border-r lg:p-3">
      {onBack && <button type="button" onClick={onBack} className="flex shrink-0 items-center gap-1.5 rounded-[7px] px-2.5 py-1.5 text-left text-xs text-muted-foreground hover:bg-accent hover:text-foreground focus-visible:outline-2 focus-visible:outline-ring lg:mb-2"><ArrowLeft className="size-3.5" aria-hidden="true" />ワークスペース</button>}
      <h2 className="hidden px-2.5 pb-1 text-sm font-semibold lg:block">AoiDots 設定</h2>
      {settingCategories.map(({id, label, icon: Icon, group}, index) => <Fragment key={id}>
        {index > 0 && settingCategories[index - 1].group !== group && <span aria-hidden="true" className="mx-1 h-5 w-px shrink-0 bg-border-subtle lg:mx-2.5 lg:my-1.5 lg:h-px lg:w-auto" />}
        {(index === 0 || settingCategories[index - 1].group !== group) && <span className="hidden px-2.5 pb-0.5 pt-1 text-[11px] font-medium text-muted-foreground lg:block">{group}</span>}
        <button type="button" aria-current={category === id ? "page" : undefined} onClick={() => selectCategory(id)} className={"relative flex shrink-0 items-center gap-2.5 rounded-[7px] px-2.5 py-1.5 text-left text-[13px] focus-visible:outline-2 focus-visible:outline-ring " + (category === id ? "bg-primary/10 font-semibold text-foreground before:absolute before:inset-y-1.5 before:left-0 before:w-0.5 before:rounded-full before:bg-primary" : "text-muted-foreground hover:bg-accent/60 hover:text-foreground")}>
          <Icon className={"size-4 shrink-0 " + (category === id ? "text-primary" : "")} aria-hidden="true" /><span className="min-w-0 flex-1 truncate">{label}</span>
          {status[id] && <span className={"hidden shrink-0 text-[11px] font-normal tabular-nums lg:inline " + (status[id]!.warn ? "text-warning" : "text-muted-foreground")}>{status[id]!.text}</span>}
        </button>
      </Fragment>)}
    </nav>}
    <div className={workspace ? "min-h-0 min-w-0 flex-1 overflow-auto px-4 py-4 lg:px-6 lg:py-5" : ""}>
      <div className={workspace ? "mx-auto w-full " + width : ""} data-testid="aoidots-settings-content">
        {workspace && visited.includes("basic") && <div hidden={category !== "basic"}><AoiDotsModeControl variant="settings" enabled={visible && category === "basic"} /></div>}
        {(!workspace || visitedControl) && <div hidden={workspace && !control}><AoiDotsControlSettings enabled={visible && (!workspace || control)} section={workspace ? category === "harness" ? "harness" : "control" : undefined} /></div>}
        {(!workspace || visitedPriority) && <div hidden={workspace && !priority}><AoiDotsPrioritySettings section={workspace ? lastPriority : undefined} /></div>}
        {(!workspace || visited.includes("fastsh")) && <div hidden={workspace && category !== "fastsh"}><AoiDotsFastshSettings /></div>}
        {(!workspace || visited.includes("context")) && <div hidden={workspace && category !== "context"}><AoiDotsContextSettings /></div>}
      </div>
    </div>
  </div>;
});

const EMPTY_HEADER: AoiDotsResidentHeader = {
  sessionId: null,
  busy: false,
  connected: false,
};

function PanelIconButton({
  label,
  shortcut,
  onClick,
  disabled,
  testId,
  pressed,
  children,
  text,
}: {
  label: string;
  shortcut?: string;
  onClick: () => void;
  disabled?: boolean;
  testId: string;
  pressed?: boolean;
  children: React.ReactNode;
  text?: string;
}) {
  return (
    <Tooltip>
      <TooltipTrigger
        render={
          <button
            type="button"
            data-testid={testId}
            aria-label={label}
            aria-pressed={pressed}
            aria-keyshortcuts={shortcut}
            disabled={disabled}
            onClick={onClick}
            className={"inline-flex h-7 shrink-0 items-center justify-center gap-1.5 rounded-[7px] text-text-secondary transition-colors hover:bg-surface-slate hover:text-primary aria-pressed:bg-primary-container aria-pressed:text-on-primary-container focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-primary disabled:pointer-events-none disabled:opacity-40 " + (text ? "px-2 text-xs" : "w-7")}
          />
        }
      >
        {children}{text ? <span className="hidden sm:inline">{text}</span> : null}
      </TooltipTrigger>
      <TooltipContent side="bottom" sideOffset={6}>
        <span>{label}</span>
        {shortcut ? (
          <kbd data-slot="kbd" className="rounded border border-current/30 px-1 py-0.5 font-mono text-[10px]">
            {shortcut}
          </kbd>
        ) : null}
      </TooltipContent>
    </Tooltip>
  );
}

/**
 * どの画面からでも開ける AoiDots のパネル。広い画面ではヘッダーの下・右端に
 * 重ねて出し（背景を暗くせず、下の画面の操作を奪わない）、狭い画面では全画面の
 * シートにする。閉じても会話・下書き・接続を保つため、外さずに隠す。
 */
export function AoiDotsPanel() {
  const { open, setOpen, activated, setAttention, panelRef, workspaceActive } = useAoiDots();
  const visible = open || workspaceActive;
  const router = useRouter();
  const isAdmin = useIsAdmin() === true;
  const [header, setHeader] = useState<AoiDotsResidentHeader>(EMPTY_HEADER);
  const [resetSignal, setResetSignal] = useState(0);
  const [tab, setTab] = useState<"conversation" | "settings">("conversation");
  const [settingsActivated, setSettingsActivated] = useState(false);
  const [workspaceView, setWorkspaceView] = useState<"conversation" | "settings">("conversation");
  const [leftVisible, setLeftVisible] = useState(true);
  const [rightVisible, setRightVisible] = useState(true);
  const [mobileRail, setMobileRail] = useState<"left" | "right" | null>(null);
  const [workspaceDialog, setWorkspaceDialog] = useState<WorkspaceDialog>(null);
  const [workspaceCenterView, setWorkspaceCenterView] = useState<WorkspaceCenterView>("chat");
  const ownerId = useCurrentUserId();
  const history = useWorkspaceHistory(workspaceActive, ownerId);
  const [snapshot, setSnapshot] = useState<{ data: AoiDotsStateSnapshot | null; loading: boolean; error: string | null }>({ data: null, loading: true, error: null });
  const [selectedJob, setSelectedJob] = useState<AoiDotsJobSummary | null>(null);
  const [jobTab, setJobTab] = useState<"steps" | "conversation">("steps");
  const [taskId, setTaskId] = useState<string | null>(null);
  const [resourceMessages, setResourceMessages] = useState<{ sessionId: string; messages: ConversationMessage[] } | null>(null);
  const onSnapshotChange = useCallback((data: AoiDotsStateSnapshot | null, loading: boolean, error: string | null) => setSnapshot({ data, loading, error }), []);
  const combinedSnapshot = useMemo(() => {
    if (!snapshot.data) return snapshot.data;
    const active = new Set(snapshot.data.jobs.map(job => job.id));
    return { ...snapshot.data, jobs: [...snapshot.data.jobs, ...(history.data ?? []).filter(job => !active.has(job.id))] };
  }, [snapshot.data, history.data]);
  const workspaceSnapshot = { ...snapshot, data: combinedSnapshot, historyLoading: history.isLoading, historyError: Boolean(history.error), onRetryHistory: () => void history.mutate() };
  const queue = combinedSnapshot ? jobQueueGroups(combinedSnapshot.jobs, new Set(combinedSnapshot.unreported.filter(item => item.kind === "failed").map(item => item.job_id))) : null;
  const activeCount = queue?.active.length;
  const showSettings = workspaceActive ? workspaceView === "settings" : tab === "settings";
  const showConversation = workspaceActive ? workspaceView === "conversation" : tab === "conversation";
  const selectJob = useCallback((job: AoiDotsJobSummary, initialTab: "steps" | "conversation" = "steps") => {
    setSelectedJob(job);
    setJobTab(initialTab);
  }, []);
  const openWorkspaceJob = useCallback((job: AoiDotsJobSummary) => {
    selectJob(job, "conversation");
    setWorkspaceCenterView("job");
    setWorkspaceDialog(null);
  }, [selectJob]);
  const onFullPage = useCallback(() => { setWorkspaceDialog(null); setWorkspaceCenterView("chat"); setOpen(false); }, [setOpen]);
  const toggleRail = (side: "left" | "right") => {
    if (window.matchMedia?.("(min-width: 1024px)").matches !== false) {
      if (side === "left") setLeftVisible(value => !value); else setRightVisible(value => !value);
    } else setMobileRail(value => value === side ? null : side);
  };
  const showAgentMap = useCallback(() => {
    setOpen(false);
    router.push("/settings/agent-composition?view=agents");
  }, [router, setOpen]);
  useEffect(() => {
    if (!workspaceActive || !header.sessionId) return;
    const sessionId = header.sessionId;
    const controller = new AbortController();
    // 会話 messages API の上限は 50 件（app/api/conversations/[id]/messages の MESSAGE_PAGE_MAX）。超えると 400 になる。
    const load = () => void chatApi.getMessages(sessionId, undefined, controller.signal, { limit: 50 }).then(data => {
      if (!controller.signal.aborted) setResourceMessages({ sessionId, messages: data.messages });
    }).catch(() => {});
    load();
    const timer = window.setInterval(load, 30000);
    return () => { controller.abort(); window.clearInterval(timer); };
  }, [workspaceActive, header.sessionId]);

  const startNewConversation = useCallback(() => {
    setWorkspaceCenterView("chat");
    setWorkspaceView("conversation");
    setResetSignal((value) => value + 1);
  }, []);

  /** 設定から会話へ戻り、フォーカスを上段の設定ボタンへ返す。 */
  const closeSettings = useCallback(() => {
    setWorkspaceView("conversation");
    window.requestAnimationFrame(() => panelRef.current?.querySelector<HTMLButtonElement>('[data-testid="aoidots-workspace-tab-settings"]')?.focus());
  }, [panelRef]);

  const handleKeyDown = useCallback(
    (event: ReactKeyboardEvent<HTMLElement>) => {
      if (event.key !== "Escape" || event.defaultPrevented) return;
      if (workspaceActive && workspaceView !== "settings") return;
      if (event.nativeEvent.isComposing || event.keyCode === 229) return;
      // ポータルに出たメニュー・ダイアログの Esc はそれ自身を閉じるためのもの。
      const target = event.target;
      if (!(target instanceof Node) || !event.currentTarget.contains(target)) return;
      if (!escapeClosesPanel(target)) return;
      event.preventDefault();
      if (workspaceActive) closeSettings();
      else setOpen(false);
    },
    [closeSettings, setOpen, workspaceActive, workspaceView],
  );

  return (
    <>
    <aside
      ref={panelRef}
      aria-label="AoiDots"
      role={workspaceActive ? "main" : undefined}
      aria-hidden={!visible}
      inert={!visible}
      data-testid="aoidots-panel"
      data-aoidots-open={visible ? "true" : "false"}
      data-aoidots-workspace={workspaceActive ? "true" : "false"}
      onKeyDown={handleKeyDown}
      className={workspaceActive ? "relative flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden bg-background text-on-surface" : `fixed inset-0 z-[70] flex flex-col bg-background text-on-surface transition-transform duration-200 ease-out md:inset-auto md:top-14 md:right-0 md:bottom-0 md:w-[clamp(26rem,40vw,44rem)] md:border-l md:border-border md:shadow-2xl ${
        open ? "pointer-events-auto translate-x-0" : "pointer-events-none translate-x-full"
      }`}
    >
      <div
        className="flex min-h-10 shrink-0 flex-wrap items-center gap-1.5 border-b border-border-subtle bg-background px-3 py-1"
        data-testid="aoidots-panel-header"
      >
        {workspaceActive && <PanelIconButton label="仕事欄を切り替える" onClick={() => toggleRail("left")} pressed={showConversation && (leftVisible || mobileRail === "left")} testId="aoidots-workspace-left-toggle"><PanelLeft className="size-4" /></PanelIconButton>}
        {workspaceActive ? <AoiDotsChatModeSwitch /> : <Bot className="size-4 shrink-0 text-primary" aria-hidden="true" />}
        <div className="min-w-[3rem] flex-1">
          <div className="flex min-w-0 items-center gap-2">
            {!workspaceActive ? <span className="shrink-0 text-sm font-semibold">AoiDots</span> : null}
            {header.busy ? (
              <span className="inline-flex shrink-0 items-center gap-1 text-xs font-medium text-primary" role="status">
                <span className="size-1.5 motion-safe:animate-pulse rounded-full bg-primary" aria-hidden="true" />
                生成中…
              </span>
            ) : null}
          </div>
          <div className="flex min-w-0 items-center gap-1.5 text-[11px] text-text-secondary">
            <span className="min-w-0 truncate" data-testid="aoidots-panel-title">
              {workspaceActive ? (activeCount == null ? "状態取得中" : <span className="inline-flex min-w-0 items-center gap-2.5 tabular-nums">
                {([
                  { key: "active", count: activeCount, label: "実行中", title: "実行中Job", Icon: CirclePlay, tone: "text-success" },
                  { key: "waiting", count: queue!.waiting.length, label: "待機", title: "待機中Job", Icon: CirclePause, tone: "text-warning" },
                  { key: "attention", count: queue!.attention.length + queue!.active.filter(({ job }) => jobAttention(job)).length, label: "要対応", title: "要対応Job（稼働中の確認事項を含む）", Icon: CircleAlert, tone: "text-destructive" },
                ] as const).map(({ key, count, label, title, Icon, tone }) => <span key={key} data-testid={"aoidots-count-" + key} aria-label={count + " " + label} title={title} className={"inline-flex items-center gap-1 " + (count > 0 ? tone + " font-medium" : "text-muted-foreground")}>
                  <Icon className="size-3.5" aria-hidden="true"/>{count}<span className="hidden lg:inline">{label}</span>
                </span>)}
              </span>) : "常駐アシスタント"}
            </span>
          </div>
        </div>
        {workspaceActive ? <ChatRelatedPopover sessionId={header.sessionId} messages={resourceMessages?.sessionId === header.sessionId ? resourceMessages?.messages : undefined} live={header.busy} onTaskClick={setTaskId} /> : null}
        {workspaceActive && <>
          <PanelIconButton label="設定" text="設定" onClick={() => { if (workspaceView === "settings") closeSettings(); else { setWorkspaceView("settings"); setSettingsActivated(true); setWorkspaceDialog(null); setMobileRail(null); } }} pressed={workspaceView === "settings"} testId="aoidots-workspace-tab-settings"><Settings2 className="size-4" /></PanelIconButton>
        </>}
        <PanelIconButton
          label="新しい会話"
          text={workspaceActive ? "新しい会話" : undefined}
          onClick={startNewConversation}
          testId="aoidots-new-conversation"
        >
          <SquarePen className="size-4" aria-hidden="true" />
        </PanelIconButton>
        {isAdmin ? (
          <PanelIconButton
            label="Agent Map（AoiDots と配下の Agent）"
            onClick={showAgentMap}
            testId="aoidots-open-agent-map"
            text={workspaceActive ? "Agent Map" : undefined}
          >
            <Workflow className="size-4" aria-hidden="true" />
          </PanelIconButton>
        ) : null}
        {workspaceActive && <PanelIconButton label="稼働状況" onClick={() => { setWorkspaceView("conversation"); toggleRail("right"); }} pressed={showConversation && (rightVisible || mobileRail === "right")} testId="aoidots-workspace-right-toggle"><PanelRight className="size-4" /></PanelIconButton>}
        {!workspaceActive ? <PanelIconButton
          label="AoiDotsを閉じる"
          shortcut="Esc"
          onClick={() => setOpen(false)}
          testId="aoidots-close"
        >
          <X className="size-4" aria-hidden="true" />
        </PanelIconButton> : null}
      </div>
      {!workspaceActive ? <div role="tablist" aria-label="AoiDots の表示" className="flex shrink-0 border-b border-border" onKeyDown={(event) => {
        const tabs = ["conversation", "settings"] as const;
        if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
        event.preventDefault();
        const index = tabs.indexOf(tab);
        const next = event.key === "Home" ? tabs[0] : event.key === "End" ? tabs[1] : tabs[(index + 1) % 2];
        setTab(next);
        if (next === "settings") setSettingsActivated(true);
        document.getElementById(`aoidots-${next}-tab`)?.focus();
      }}>
        {([ ["conversation", "会話"], ["settings", "設定"] ] as const).map(([id, label]) => <button key={id} id={`aoidots-${id}-tab`} type="button" role="tab" aria-controls={`aoidots-${id}-panel`} aria-selected={tab === id} tabIndex={tab === id ? 0 : -1} onClick={() => { setTab(id); if (id === "settings") setSettingsActivated(true); }} className={`px-4 py-2 text-sm ${tab === id ? "border-b-2 border-primary font-semibold" : "text-text-secondary"}`}>{label}</button>)}
      </div> : null}
      {activated ? (
        <div className="flex min-h-0 min-w-0 flex-1 overflow-hidden" style={{ display: showConversation ? "flex" : "none" }} inert={!showConversation}>
          <AoiDotsWorkspaceLayout
            active={workspaceActive && showConversation}
            snapshot={workspaceSnapshot}
            selectedJob={selectedJob}
            onSelectJob={selectJob}
            dialog={workspaceDialog}
            setDialog={setWorkspaceDialog}
            centerView={workspaceCenterView}
            setCenterView={setWorkspaceCenterView}
            leftVisible={leftVisible}
            rightVisible={rightVisible}
            mobileRail={mobileRail}
            closeMobileRail={() => setMobileRail(null)}
            onCloseRight={() => { setRightVisible(false); setMobileRail(null); }}
            renderHistory={<AoiDotsWorkspaceJobs ownerId={ownerId} snapshot={combinedSnapshot} loading={snapshot.loading || history.isLoading} error={snapshot.error ?? (history.error ? "終了した仕事を取得できませんでした。" : null)} selected={null} initialFilter="finished" onSelect={(job, initialTab) => { selectJob(job, initialTab); setWorkspaceCenterView("job"); setWorkspaceDialog(null); }} onBack={() => setWorkspaceDialog(null)} />}
            renderDetail={job => <AoiDotsJobConversation key={job.id + ":" + jobTab} jobId={job.id} title={job.title} initialTab={jobTab} workspace open onBack={() => setWorkspaceCenterView("chat")} onFullPage={onFullPage} />}
          >
            <div id="aoidots-conversation-panel" role={workspaceActive ? undefined : "tabpanel"} aria-labelledby={workspaceActive ? undefined : "aoidots-conversation-tab"} className="@container/aoidots flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden">
              {!workspaceActive ? <AoiDotsExecutionTimeline enabled={open && tab === "conversation"} /> : null}
              <AoiDotsResidentView key="resident-view"
                open={visible}
                workspace={workspaceActive}
                onWorkspaceJob={openWorkspaceJob}
                onSnapshotChange={onSnapshotChange}
                onHeaderChange={setHeader}
                onAttentionChange={setAttention}
                resetSignal={resetSignal}
                onOpenJobFullPage={onFullPage}
              />
            </div>
          </AoiDotsWorkspaceLayout>
        </div>
      ) : null}
      {activated && settingsActivated ? <div id="aoidots-settings-panel" role={workspaceActive ? undefined : "tabpanel"} aria-labelledby={workspaceActive ? undefined : "aoidots-settings-tab"} hidden={!showSettings} className={showSettings ? "flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden" : "hidden"}><WorkspaceSettings workspace={workspaceActive} visible={visible && showSettings} onBack={workspaceActive ? closeSettings : undefined} /></div> : null}
      {workspaceActive && taskId ? <TaskDetailModal taskId={taskId} open onOpenChange={value => { if (!value) setTaskId(null); }} onTaskUpdated={() => window.dispatchEvent(new Event("aoitalk-task-updated"))} /> : null}
    </aside>
    </>
  );
}
