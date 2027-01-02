"use client";

import { useEffect, useLayoutEffect, useMemo, useRef, useState, useSyncExternalStore } from "react";
import { Loader2, X } from "lucide-react";
import { Input } from "@/components/ui/input";
import {
  Popover,
  PopoverContent,
  PopoverTrigger,
} from "@/components/ui/popover";
import { AssigneeSelector } from "./assignee-selector";
import type { TaskAssignee } from "@/lib/task-api";
import {
  listTaskAgentCandidates,
  registeredTaskAgents,
  taskAgentNames,
  isEffectiveTaskAssignment,
  type TaskAssignmentProjection,
  MAX_TASK_AGENT_ASSIGNEES,
  normalizeTaskAgentAssignees,
  taskAgentAssigneeKey,
  type TaskAgentAssignee,
} from "@/lib/task-agent-assignees";

const pendingTaskWrites = new Set<string>();
const pendingListeners = new Set<() => void>();
function subscribePending(listener: () => void) {
  pendingListeners.add(listener);
  return () => { pendingListeners.delete(listener); };
}
function notifyPending() { for (const listener of pendingListeners) listener(); }

export function TaskAssigneeSelector({
  projectId,
  taskId,
  taskRevision,
  assignees,
  agentAssignees,
  disabled = false,
  readOnly = false,
  onHumanChange,
  onAgentChange,
}: {
  projectId: string;
  taskId: string;
  taskRevision?: string | null;
  assignees: TaskAssignee[];
  agentAssignees: TaskAgentAssignee[];
  disabled?: boolean;
  readOnly?: boolean;
  onHumanChange: (ids: string[]) => Promise<unknown> | void;
  onAgentChange: (agents: TaskAgentAssignee[]) => Promise<unknown> | void;
}) {
  const [open, setOpen] = useState(false);
  const [agents, setAgents] = useState<{ id: string; display_name: string }[]>([]);
  const [storedProjection, setProjection] = useState<TaskAssignmentProjection | null>(null);
  const projection = !disabled && storedProjection?.task_id === taskId ? storedProjection : null;
  const taskToken = useMemo(() => ({ taskId }), [taskId]);
  const taskScope = useRef<object | null>(taskToken);
  useLayoutEffect(() => {
    taskScope.current = taskToken;
    return () => { if (taskScope.current === taskToken) taskScope.current = null; };
  }, [taskToken]);
  const readVersion = useRef(0);
  const [projectionFailed, setProjectionFailed] = useState(false);
  const [refreshVersion, setRefreshVersion] = useState(0);
  const [loading, setLoading] = useState(false);
  const [loadFailed, setLoadFailed] = useState(false);
  const saving = useSyncExternalStore(subscribePending, () => pendingTaskWrites.has(taskId), () => false);
  const [error, setError] = useState("");
  const [source, setSource] = useState("dot");
  const [workerId, setWorkerId] = useState("");
  const [workerName, setWorkerName] = useState("");
  const mounted = useRef(true);
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);

  useEffect(() => {
    if (disabled || !taskId) return;
    let cancelled = false;
    const version = ++readVersion.current;
    void Promise.resolve().then(() => {
      if (cancelled) return null;
      setProjectionFailed(false);
      return registeredTaskAgents.read(taskId);
    }).then((value) => {
      if (!cancelled && version === readVersion.current) setProjection(value);
    }).catch(() => {
      if (!cancelled && version === readVersion.current) { setProjection(null); setProjectionFailed(true); }
    });
    return () => { cancelled = true; };
  }, [taskId, taskRevision, open, refreshVersion, disabled]);

  useEffect(() => {
    if (!open || disabled || readOnly || !projection?.can_manage) return;
    let cancelled = false;
    void Promise.resolve().then(() => {
      if (cancelled) return [];
      setLoading(true);
      setLoadFailed(false);
      return listTaskAgentCandidates();
    })
      .then((rows) => {
        if (!cancelled) setAgents(rows);
      })
      .catch(() => {
        if (!cancelled) {
          setAgents([]);
          setLoadFailed(true);
        }
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [open, disabled, readOnly, projectId, projection?.can_manage]);

  async function save(action: () => Promise<unknown> | void): Promise<boolean> {
    if (disabled || readOnly || pendingTaskWrites.has(taskId)) return false;
    pendingTaskWrites.add(taskId);
    notifyPending();
    setError("");
    try {
      const result = await action();
      // The Task persistence hook returns null after a failed or stale save.
      if (result === null)
        throw new Error(
          "保存に失敗しました。現在の担当を確認して再試行してください。",
        );
      return true;
    } catch {
      if (mounted.current && taskScope.current === taskToken)
        setError(
          "保存に失敗しました。現在の担当を確認して再試行してください。",
        );
      return false;
    } finally {
      pendingTaskWrites.delete(taskId);
      notifyPending();
    }
  }

  const saveAgents = (next: TaskAgentAssignee[]) =>
    save(() => onAgentChange(normalizeTaskAgentAssignees(next)));
  async function changeRegistered(action: () => Promise<unknown>) {
    if (!projection?.can_manage) return;
    await save(async () => {
      try { await action(); }
      finally {
        // Also reconcile after uncertain writes. Never repeat a create blindly.
        if (mounted.current && taskScope.current === taskToken) {
          const version = ++readVersion.current;
          try { const next = await registeredTaskAgents.read(taskId); if (mounted.current && taskScope.current === taskToken && version === readVersion.current) setProjection(next); }
          catch { if (mounted.current && taskScope.current === taskToken && version === readVersion.current) { setProjection(null); setProjectionFailed(true); } }
        }
      }
    });
  }
  const names = taskAgentNames(agentAssignees, projection?.assignments ?? []);
  const rowClass =
    "flex w-full items-center gap-2 rounded px-2 py-1.5 text-left text-xs hover:bg-accent disabled:opacity-50";

  return (
    <Popover
      open={open}
      onOpenChange={(value) => {
        if (!disabled) setOpen(value);
      }}
    >
      <PopoverTrigger
        render={
          <button
            type="button"
            disabled={disabled}
            aria-label="担当を変更"
            className="flex min-h-6 min-w-0 max-w-full items-center gap-1.5 rounded px-1 -mx-1 text-xs hover:bg-muted/50 disabled:opacity-60"
          />
        }
      >
        <span className="truncate">
          {names.join("、") || (projection ? "未設定" : projectionFailed ? "登録担当を確認できません" : "担当を確認中")}
        </span>
        {saving ? (
          <Loader2 aria-label="保存中" className="size-3 animate-spin" />
        ) : null}
      </PopoverTrigger>
      <PopoverContent className="w-80 max-h-[min(28rem,var(--available-height))] overflow-y-auto overscroll-contain p-3" align="start">
        <div className="space-y-3">
          <section aria-label="人間の担当" className="space-y-2 border-b pb-3">
            <h3 className="text-xs font-medium">人間の担当</h3>
            {readOnly ? (
              <p className="text-xs">
                {assignees
                  .map((row) => row.display_name || row.username || row.user_id)
                  .join("、") || "未設定"}
              </p>
            ) : (
              <AssigneeSelector
                projectId={projectId}
                assignees={assignees}
                disabled={disabled || saving}
                onChange={(ids) => save(() => onHumanChange(ids))}
              />
            )}
          </section>
          <section aria-label="エージェントの担当" className="space-y-2">
            <h3 className="text-xs font-medium">エージェントの担当</h3>
            {!projection && (
              <p className="text-xs text-muted-foreground">
                {projectionFailed ? "登録担当を取得できません" : "登録担当を取得中..."}
                {projectionFailed && <button type="button" onClick={() => setRefreshVersion((value) => value + 1)}>再読み込み</button>}
              </p>
            )}
            {projection?.truncated && <p className="text-xs text-destructive">登録担当が多いため一部のみ表示しています。Agent管理画面で確認してください。</p>}
            {projection?.assignments.map((row) => (
              <div key={row.id} className="flex items-center gap-2 rounded bg-muted/50 px-2 py-1 text-xs">
                <div className="min-w-0 flex-1">
                  <div>{row.display_name}</div>
                  <div className="truncate text-muted-foreground">{row.agent_id}</div>
                  <div className="text-muted-foreground">{row.assignment_role}{!isEffectiveTaskAssignment(row) ? "（有効期間外）" : ""}</div>
                  {(row.active_from || row.active_until) && <div className="text-muted-foreground">{row.active_from || "開始指定なし"} ～ {row.active_until || "終了指定なし"}</div>}
                </div>
                {!readOnly && projection.can_manage && <button type="button" disabled={saving} aria-label={`${row.display_name}の${row.assignment_role}担当を外す`} onClick={() => void changeRegistered(() => registeredTaskAgents.revoke(row.agent_id, row.id))}><X className="size-3.5" /></button>}
              </div>
            ))}
            {agentAssignees.map((row) => (
              <div
                key={taskAgentAssigneeKey(row)}
                className="flex items-center gap-2 rounded bg-muted/50 px-2 py-1 text-xs"
              >
                <div className="min-w-0 flex-1">
                  <div className="truncate">{row.display_name}</div>
                  <div className="truncate text-muted-foreground">
                    {row.source}: {row.id}
                  </div>
                </div>
                {!readOnly && (
                  <button
                    type="button"
                    aria-label={`${row.display_name}の担当を外す`}
                    disabled={saving}
                    onClick={() =>
                      void saveAgents(
                        agentAssignees.filter(
                          (item) =>
                            taskAgentAssigneeKey(item) !==
                            taskAgentAssigneeKey(row),
                        ),
                      )
                    }
                  >
                    <X className="size-3.5" />
                  </button>
                )}
              </div>
            ))}
            {!readOnly && (
              <>
                <div className="max-h-36 overflow-y-auto">
                  {loading ? (
                    <p className="text-xs text-muted-foreground">
                      エージェント候補を取得中...
                    </p>
                  ) : loadFailed ? (
                    <p className="text-xs text-destructive">
                      登録エージェント候補を取得できません
                    </p>
                  ) : (
                    projection?.can_manage ? agents.map((row) => {
                      const hasOwner = projection.assignments.some((item) => item.agent_id === row.id && item.assignment_role === "owner");
                      return <button type="button" key={row.id} className={rowClass} disabled={saving || hasOwner}
                        onClick={() => void changeRegistered(() => registeredTaskAgents.assign(taskId, row.id))}>
                        {row.display_name}{hasOwner ? "（owner設定済み）" : "を担当にする"}
                      </button>;
                    }) : <p className="text-xs text-muted-foreground">登録Agentの変更には管理者権限が必要です</p>
                  )}
                </div>
                <fieldset
                  disabled={
                    saving || agentAssignees.length >= MAX_TASK_AGENT_ASSIGNEES
                  }
                  className="space-y-2 border-t pt-2"
                >
                  <legend className="text-xs">外部エージェント</legend>
                  <Input
                    aria-label="識別元"
                    value={source}
                    onChange={(event) => setSource(event.target.value)}
                    maxLength={64}
                    placeholder="dot / codex / claude"
                    className="h-7 text-xs"
                  />
                  <Input
                    aria-label="エージェントID"
                    value={workerId}
                    onChange={(event) => setWorkerId(Array.from(event.target.value).slice(0, 512).join(""))}
                    placeholder="エージェントID"
                    className="h-7 text-xs"
                  />
                  <Input
                    aria-label="エージェント表示名"
                    value={workerName}
                    onChange={(event) => setWorkerName(Array.from(event.target.value).slice(0, 160).join(""))}
                    placeholder="表示名"
                    className="h-7 text-xs"
                  />
                  <button
                    type="button"
                    className={rowClass}
                    disabled={
                      !workerId.trim() || !workerName.trim() || !source.trim()
                    }
                    onClick={async () => {
                      try {
                        if (source.trim() === "aoitalk")
                          throw new Error(
                            "登録エージェントは候補から選択してください",
                          );
                        const next = normalizeTaskAgentAssignees([
                          ...agentAssignees,
                          { source, id: workerId, display_name: workerName },
                        ]);
                        if ((await saveAgents(next)) && mounted.current) {
                          setWorkerId("");
                          setWorkerName("");
                        }
                      } catch (reason) {
                        setError(
                          reason instanceof Error
                            ? reason.message
                            : "入力内容を確認してください",
                        );
                      }
                    }}
                  >
                    担当を追加
                  </button>
                </fieldset>
              </>
            )}
          </section>
          {error ? (
            <p role="alert" className="text-xs text-destructive">
              {error}
            </p>
          ) : null}
        </div>
      </PopoverContent>
    </Popover>
  );
}
