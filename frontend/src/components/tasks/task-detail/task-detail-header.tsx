"use client";

import type { RefObject } from "react";

import {
  MessageSquarePlus,
  Trash2,
  Plus,
  MoreHorizontal,
  CircleDot,
  Pencil,
} from "lucide-react";

import { Button } from "@/components/ui/button";
import { TaskProjectPicker, type TaskProjectOption } from "@/components/tasks/task-detail/task-project-picker";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import {
  SlashCommandInput,
  type CommandCandidateSelection,
} from "@/components/tasks/slash-command-input";
import {
  normalizeTaskTitle,
  taskValueCompletion,
  taskValuePreview,
} from "@/components/tasks/task-form-utils";
import type { TimeEntry, Task } from "@/lib/task-api";
import {
  formatDateTime,
  formatDuration,
  formatTimeRange,
} from "@/components/tasks/task-detail/task-detail-utils";


type SlashCandidate = ReturnType<
  typeof import("@/components/tasks/task-form-utils").buildTaskCommandCandidates
>;

export function TaskDetailHeader({
  task,
  effectiveTaskId,
  editTitle,
  editingTitle,
  setEditingTitle,
  titleInputRef,
  slashCandidates,
  entryFocus,
  allProjects,
  spaces,
  openingChat,
  triagingAgent,
  onTitleChange,
  onTitleBlur,
  onTitleSubmitIntent,
  onParseSlashCommands,
  focusDescriptionEditor,
  immediateUpdate,
  handleOpenInChat,
  handleRunAgentTriage,
  dispatchingTask = false,
  handleDispatchTask,
  handleDuplicate,
  handleDelete,
  handleDialogOpenChange,
  readOnly = false,
}: {
  task: Task;
  effectiveTaskId: string | null;
  editTitle: string;
  editingTitle: boolean;
  setEditingTitle: (value: boolean) => void;
  titleInputRef: RefObject<HTMLInputElement | null>;
  slashCandidates: SlashCandidate;
  entryFocus?: TimeEntry | null;
  allProjects: TaskProjectOption[];
  spaces: { id: string; name: string }[];
  openingChat: boolean;
  triagingAgent: boolean;
  onTitleChange: (val: string) => void;
  onTitleBlur: () => void;
  onTitleSubmitIntent: () => void;
  onParseSlashCommands: (
    text: string,
    selection?: CommandCandidateSelection,
  ) => string;
  focusDescriptionEditor: () => void;
  immediateUpdate: (
    data: Record<string, unknown>,
  ) => Promise<Task | null> | void;
  handleOpenInChat: () => void;
  handleRunAgentTriage: () => void;
  dispatchingTask?: boolean;
  handleDispatchTask?: () => void;
  handleDuplicate: () => void;
  handleDelete: () => void;
  handleDialogOpenChange: (open: boolean) => void;
  readOnly?: boolean;
}) {
  return (
    <div className="min-w-0 border-b border-border pb-3">
      {editingTitle && !readOnly ? (
        <SlashCommandInput
          inputRef={titleInputRef}
          value={editTitle}
          getValuePreview={taskValuePreview}
          getValueCompletion={taskValueCompletion}
          commandCandidates={slashCandidates}
          onChange={onTitleChange}
          onBlur={onTitleBlur}
          onSubmitIntent={onTitleSubmitIntent}
          submitOnEnter={!effectiveTaskId}
          onParseSlashCommands={onParseSlashCommands}
          className="h-auto border-none py-1 pl-0 pr-8 text-2xl font-semibold tracking-tight shadow-none focus-visible:ring-2 focus-visible:ring-ring/50 md:text-2xl"
          autoFocus
          onNavigateDown={focusDescriptionEditor}
        />
      ) : (
        <h1 className="min-w-0 pr-8 text-2xl font-semibold leading-snug tracking-tight [overflow-wrap:anywhere]">
          {readOnly ? (editTitle || task.title) : (
            <button
              type="button"
              title="タスク名を編集"
              className="group flex w-full max-w-full items-start gap-2 rounded text-left transition-colors hover:text-primary focus-visible:outline-2 focus-visible:outline-ring focus-visible:outline-offset-2"
              onClick={() => setEditingTitle(true)}
            >
              <span className="min-w-0 [overflow-wrap:anywhere]">{editTitle || task.title}</span>
              <Pencil className="mt-1 size-3.5 shrink-0 text-muted-foreground opacity-70 group-hover:opacity-100 group-focus-visible:opacity-100" aria-hidden="true" />
            </button>
          )}
        </h1>
      )}
      {entryFocus && (
        <div className="mt-2 rounded-md border border-border bg-muted/30 p-3">
          <div className="flex items-start justify-between gap-3">
            <div className="min-w-0">
              <p className="text-xs font-medium text-muted-foreground">
                作業時間の記録
              </p>
              <p className="mt-1 truncate text-sm text-muted-foreground">
                {entryFocus.project_name || "プロジェクト未設定"}
              </p>
              <p className="truncate text-base font-semibold">
                {entryFocus.task_title || task.title}
              </p>
            </div>
            <div className="shrink-0 text-right">
              <p className="text-lg font-semibold tabular-nums">
                {formatDuration(entryFocus.duration_seconds || 0)}
              </p>
              <p className="text-xs text-muted-foreground tabular-nums">
                {formatTimeRange(entryFocus.started_at, entryFocus.ended_at)}
              </p>
            </div>
          </div>
        </div>
      )}
      <div className="mt-2 flex flex-wrap items-center gap-2">
        {/* プロジェクト表示 */}
        {task.project_id && (
          <TaskProjectPicker
            projectId={task.project_id}
            projects={allProjects}
            spaces={spaces}
            readOnly={readOnly}
            onMove={async (id) => {
              const result = await immediateUpdate({ project_id: id, project_move_tree: true, parent_task_id: null });
              return !effectiveTaskId || Boolean(result && result.project_id === id);
            }}
          />
        )}

        <div className="ml-auto flex flex-wrap items-center justify-end gap-2">
          {!readOnly && (
            <Button
              type="button"
              variant="outline"
              size="sm"
              className="h-8 gap-2 rounded"
              onClick={() => void handleOpenInChat()}
              disabled={
                openingChat || !normalizeTaskTitle(editTitle || task.title)
              }
            >
              <MessageSquarePlus className="size-3.5" />
              {openingChat ? "Opening..." : "Open in Chat"}
            </Button>
          )}
          <DropdownMenu>
            <DropdownMenuTrigger aria-label="タスクのその他の操作" title="タスクのその他の操作" className="inline-flex size-8 items-center justify-center rounded border border-border bg-transparent text-muted-foreground transition-colors hover:bg-accent hover:text-accent-foreground focus-visible:outline-2 focus-visible:outline-ring">
              <MoreHorizontal className="size-4" />
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end" className="w-56 min-w-56">
              <DropdownMenuLabel>タスクの操作</DropdownMenuLabel>
              {effectiveTaskId ? (
                <>
                  {!readOnly && (
                    <>
                      {handleDispatchTask && !["closed", "done", "completed", "cancelled"].includes(task.status) && (
                        <DropdownMenuItem disabled={dispatchingTask} onClick={() => void handleDispatchTask()}>
                          <CircleDot className="size-4" />
                          {dispatchingTask ? "着手を依頼中…" : "AoiDotsに着手させる"}
                        </DropdownMenuItem>
                      )}
                      <DropdownMenuItem
                        mnemonic="A"
                        disabled={triagingAgent}
                        onClick={() => void handleRunAgentTriage()}
                      >
                        <CircleDot className="size-4" />
                        {triagingAgent ? "Preparing..." : "Prepare for Agent"}
                      </DropdownMenuItem>
                      <DropdownMenuSeparator />
                    </>
                  )}
                  <div className="px-2 py-1.5 text-xs text-muted-foreground">
                    作成: {formatDateTime(task.created_at)}
                  </div>
                  <div className="px-2 py-1.5 text-xs text-muted-foreground">
                    更新: {formatDateTime(task.updated_at)}
                  </div>
                  {task.completed_at && (
                    <div className="px-2 py-1.5 text-xs text-muted-foreground">
                      完了: {formatDateTime(task.completed_at)}
                    </div>
                  )}
                  {!readOnly && (
                    <>
                      <DropdownMenuSeparator />
                      <DropdownMenuItem
                        mnemonic="C"
                        onClick={() => void handleDuplicate()}
                      >
                        <Plus className="size-4" />
                        複製
                      </DropdownMenuItem>
                      <DropdownMenuItem
                        mnemonic="D"
                        variant="destructive"
                        onClick={() => void handleDelete()}
                      >
                        <Trash2 className="size-4" />
                        削除
                      </DropdownMenuItem>
                    </>
                  )}
                </>
              ) : (
                <DropdownMenuItem
                  mnemonic="D"
                  variant="destructive"
                  onClick={() => handleDialogOpenChange(false)}
                  disabled={readOnly}
                >
                  <Trash2 className="size-4" />
                  下書きを破棄
                </DropdownMenuItem>
              )}
            </DropdownMenuContent>
          </DropdownMenu>
        </div>
      </div>
    </div>
  );
}
