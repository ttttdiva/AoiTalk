"use client";

import { useCallback, useEffect, useMemo, useRef } from "react";

import { toast } from "sonner";

import { type Project, type Task } from "@/lib/task-api";
import type { CommandCandidateSelection } from "@/components/tasks/slash-command-input";
import {
  buildDraftTask,
  buildTaskSlashCommandFormPatch,
  normalizeTaskTitle,
} from "@/components/tasks/task-form-utils";
import { toLocalDateTimeInputValue } from "@/lib/date-time";

/**
 * タスク詳細モーダルのタイトル編集・スラッシュコマンド解析・ドラフト送信・
 * ダイアログ開閉ロジックをまとめた hook。
 * state と ref は呼び出し側が所有し、setter / ref / 書き込みハンドラを受け取る。
 * 挙動は元の TaskDetailModal と完全一致させている。
 */
export function useTaskDraftForm({
  open,
  effectiveTaskId,
  task,
  draftTask,
  allProjects,
  editTitle,
  editDescription,
  editEstHours,
  draftTagIds,
  setEditTitle,
  setEditingTitle,
  setCreatedTaskId,
  onOpenChange,
  createFromDraft,
  immediateUpdate,
  applyLocalDraftUpdate,
  buildDateTaskUpdate,
  debouncedUpdate,
  resolveTagUpdates,
  debounceRef,
  draftSuppressTitleBlurRef,
  draftSubmitIntentRef,
  draftLifecycleRef,
  persistenceLifecycleRef,
  draftSlashUpdatesRef,
  draftSlashUpdatePromiseRef,
}: {
  open: boolean;
  effectiveTaskId: string | null;
  task: Task | null;
  draftTask?: Partial<Task> | null;
  allProjects: Project[];
  editTitle: string;
  editDescription: string;
  editEstHours: string;
  draftTagIds: string[];
  setEditTitle: React.Dispatch<React.SetStateAction<string>>;
  setEditingTitle: React.Dispatch<React.SetStateAction<boolean>>;
  setCreatedTaskId: React.Dispatch<React.SetStateAction<string | null>>;
  onOpenChange: (open: boolean) => void;
  createFromDraft: (
    overrides?: Record<string, unknown>,
  ) => Promise<Task | null>;
  immediateUpdate: (data: Record<string, unknown>) => Promise<Task | null>;
  applyLocalDraftUpdate: (data: Record<string, unknown>) => void;
  buildDateTaskUpdate: (partial: {
    start_at?: string | null;
    end_at?: string | null;
    all_day?: boolean;
  }) => Record<string, unknown>;
  debouncedUpdate: (data: Record<string, unknown>) => void;
  resolveTagUpdates: (
    tagNames: string[],
    targetProjectId?: string | null,
  ) => Promise<{ tag_ids: string[] }>;
  debounceRef: React.MutableRefObject<ReturnType<typeof setTimeout> | null>;
  draftSuppressTitleBlurRef: React.MutableRefObject<boolean>;
  draftSubmitIntentRef: React.MutableRefObject<boolean>;
  draftLifecycleRef: React.MutableRefObject<number>;
  persistenceLifecycleRef: React.MutableRefObject<number>;
  draftSlashUpdatesRef: React.MutableRefObject<Record<string, unknown>>;
  draftSlashUpdatePromiseRef: React.MutableRefObject<Promise<
    Record<string, unknown>
  > | null>;
}) {
  const closingSaveGenerationRef = useRef<number | null>(null);
  const hasUnsavedDraft = useMemo(() => {
    if (effectiveTaskId || !task || !draftTask) return false;
    // Project settings and calendar selections can prefill the form. Only
    // changes relative to the initial draft are unsaved user input.
    const initial = buildDraftTask(draftTask);
    const initialTagIds = (draftTask as { tag_ids?: unknown }).tag_ids;
    const initialTags = Array.isArray(initialTagIds)
      ? initialTagIds.filter((id): id is string => typeof id === "string")
      : [];
    return (
      normalizeTaskTitle(editTitle) !== normalizeTaskTitle(initial.title) ||
      editDescription.trim() !== (initial.description ?? "").trim() ||
      (editEstHours.trim() ? Number(editEstHours) : null) !== (initial.estimated_hours ?? null) ||
      draftTagIds.length !== initialTags.length ||
      draftTagIds.some((id) => !initialTags.includes(id)) ||
      task.project_id !== initial.project_id ||
      task.start_at !== initial.start_at ||
      task.end_at !== initial.end_at ||
      task.all_day !== initial.all_day ||
      task.status !== initial.status ||
      task.priority !== initial.priority ||
      task.parent_task_id !== initial.parent_task_id ||
      task.reminder_offsets.length !== initial.reminder_offsets.length ||
      task.reminder_offsets.some((offset) => !initial.reminder_offsets.includes(offset)) ||
      task.notifications_enabled !== initial.notifications_enabled ||
      task.auto_close_on_due !== initial.auto_close_on_due
    );
  }, [draftTagIds, draftTask, editDescription, editEstHours, editTitle, effectiveTaskId, task]);

  const handleDialogOpenChange = useCallback(
    (nextOpen: boolean) => {
      if (nextOpen) {
        onOpenChange(true);
        return;
      }

      if (!effectiveTaskId) {
        if (hasUnsavedDraft && !draftSubmitIntentRef.current) {
          const shouldClose = window.confirm(
            "入力中の新規タスクを保存せずに閉じますか？",
          );
          if (!shouldClose) {
            draftSuppressTitleBlurRef.current = false;
            return;
          }
        }

        draftSuppressTitleBlurRef.current = true;
        draftSubmitIntentRef.current = false;
        draftLifecycleRef.current += 1;
        setCreatedTaskId(null);
      }

      const generation = persistenceLifecycleRef.current;
      if (closingSaveGenerationRef.current === generation) return;
      // Closing clears the debounce timer; save any queued text before that
      // happens instead of silently dropping an existing task's last edit.
      if (effectiveTaskId && debounceRef.current && task) {
        clearTimeout(debounceRef.current);
        debounceRef.current = null;
        const updates: Record<string, unknown> = {};
        if (editTitle !== task.title) updates.title = editTitle;
        if (editDescription !== (task.description ?? "")) {
          updates.description = editDescription;
        }
        if (Object.keys(updates).length > 0) {
          closingSaveGenerationRef.current = generation;
          void immediateUpdate(updates).then((updated) => {
            if (closingSaveGenerationRef.current === generation) {
              closingSaveGenerationRef.current = null;
            }
            if (persistenceLifecycleRef.current !== generation) return;
            // New edits during the save must not be closed or overwritten.
            if (debounceRef.current) return;
            if (updated) onOpenChange(false);
            else {
              debouncedUpdate(updates);
              toast.error("タスクの自動保存に失敗しました。");
            }
          });
          return;
        }
      }
      onOpenChange(false);
    },
    [
      effectiveTaskId,
      hasUnsavedDraft,
      persistenceLifecycleRef,
      debounceRef,
      task,
      editTitle,
      editDescription,
      immediateUpdate,
      debouncedUpdate,
      onOpenChange,
      draftSubmitIntentRef,
      draftSuppressTitleBlurRef,
      draftLifecycleRef,
      setCreatedTaskId,
    ],
  );

  const handleDraftSubmitIntent = useCallback(
    async (submitOverrides: Record<string, unknown> = {}) => {
      if (effectiveTaskId) return;
      const overrides: Record<string, unknown> = {};
      const hasInlineSlash = editTitle.includes("/");
      if (!hasInlineSlash) {
        const pendingSlashUpdates = draftSlashUpdatePromiseRef.current
          ? await draftSlashUpdatePromiseRef.current
          : null;
        Object.assign(
          overrides,
          pendingSlashUpdates ?? draftSlashUpdatesRef.current,
        );
        delete overrides.title;
      }

      let finalTitle = editTitle;
      if (hasInlineSlash) {
        const patch = buildTaskSlashCommandFormPatch({
          text: editTitle,
          currentStartAt:
            toLocalDateTimeInputValue(task?.start_at, {
              allDay: task?.all_day === true,
            }) ?? null,
          currentEndAt:
            toLocalDateTimeInputValue(task?.end_at, {
              allDay: task?.all_day === true,
            }) ?? null,
          projects: allProjects,
        });
        finalTitle = patch.title;
        if (patch.title !== editTitle) {
          setEditTitle(patch.title);
          overrides.title = patch.title;
        }
        if (patch.startAt !== undefined || patch.endAt !== undefined) {
          Object.assign(
            overrides,
            buildDateTaskUpdate({
              start_at: patch.startAt ?? undefined,
              end_at: patch.endAt ?? undefined,
            }),
          );
        }
        if (patch.allDay !== undefined) overrides.all_day = patch.allDay;
        if (patch.status) overrides.status = patch.status;
        if (patch.priority) overrides.priority = patch.priority;
        if (patch.targetProjectId) overrides.project_id = patch.targetProjectId;
        if (patch.tagNames && patch.tagNames.length > 0) {
          const tagProjectId =
            typeof overrides.project_id === "string"
              ? overrides.project_id
              : task?.project_id || draftTask?.project_id || null;
          Object.assign(
            overrides,
            await resolveTagUpdates(patch.tagNames, tagProjectId),
          );
        }
      }
      Object.assign(overrides, submitOverrides);
      if (Object.keys(overrides).length > 0) {
        draftSlashUpdatesRef.current = {
          ...draftSlashUpdatesRef.current,
          ...overrides,
        };
      }

      const normalizedTitle = normalizeTaskTitle(finalTitle);
      if (!normalizedTitle) return;
      draftSubmitIntentRef.current = true;
      const created = await createFromDraft({
        ...overrides,
        title: normalizedTitle,
      });
      if (!created) {
        draftSubmitIntentRef.current = false;
        return;
      }
      setEditingTitle(false);
      handleDialogOpenChange(false);
    },
    [
      allProjects,
      buildDateTaskUpdate,
      createFromDraft,
      editTitle,
      effectiveTaskId,
      handleDialogOpenChange,
      resolveTagUpdates,
      task?.all_day,
      task?.end_at,
      task?.project_id,
      task?.start_at,
      draftTask?.project_id,
      setEditTitle,
      setEditingTitle,
      draftSlashUpdatePromiseRef,
      draftSlashUpdatesRef,
      draftSubmitIntentRef,
    ],
  );

  useEffect(() => {
    if (open && !effectiveTaskId) {
      draftSuppressTitleBlurRef.current = false;
      draftSubmitIntentRef.current = false;
    }
    if (!open || effectiveTaskId) return;

    const handlePointerDown = (event: PointerEvent) => {
      const target = event.target as HTMLElement | null;
      if (!target) return;
      if (
        target.closest('[data-slot="dialog-close"]') ||
        target.closest('[data-slot="dialog-overlay"]')
      ) {
        draftSuppressTitleBlurRef.current = true;
      }
    };

    const handleEscapeKey = (event: KeyboardEvent) => {
      if (event.defaultPrevented || event.key !== "Escape") return;
      draftSuppressTitleBlurRef.current = true;
    };

    document.addEventListener("pointerdown", handlePointerDown, true);
    window.addEventListener("keydown", handleEscapeKey, true);
    return () => {
      document.removeEventListener("pointerdown", handlePointerDown, true);
      window.removeEventListener("keydown", handleEscapeKey, true);
    };
  }, [effectiveTaskId, open, draftSubmitIntentRef, draftSuppressTitleBlurRef]);

  const buildSlashFormPatch = useCallback(
    (
      text: string,
      preserveTrailingSpace = false,
      selection?: CommandCandidateSelection,
    ) =>
      buildTaskSlashCommandFormPatch({
        text,
        currentStartAt:
          toLocalDateTimeInputValue(task?.start_at, {
            allDay: task?.all_day === true,
          }) ?? null,
        currentEndAt:
          toLocalDateTimeInputValue(task?.end_at, {
            allDay: task?.all_day === true,
          }) ?? null,
        projects: allProjects,
        preserveTrailingSpace,
        selection,
      }),
    [allProjects, task?.all_day, task?.end_at, task?.start_at],
  );

  const buildSlashUpdates = useCallback(
    async (
      patch: ReturnType<typeof buildSlashFormPatch>,
      originalText: string,
    ): Promise<Record<string, unknown>> => {
      const updates: Record<string, unknown> = {};
      if (patch.title !== originalText) updates.title = patch.title;
      if (patch.startAt !== undefined || patch.endAt !== undefined) {
        Object.assign(
          updates,
          buildDateTaskUpdate({
            start_at: patch.startAt ?? undefined,
            end_at: patch.endAt ?? undefined,
          }),
        );
      }
      if (patch.allDay !== undefined) updates.all_day = patch.allDay;
      if (patch.status) updates.status = patch.status;
      if (patch.targetProjectId) updates.project_id = patch.targetProjectId;
      if (patch.tagNames && patch.tagNames.length > 0) {
        const tagProjectId =
          typeof updates.project_id === "string"
            ? updates.project_id
            : task?.project_id || draftTask?.project_id || null;
        Object.assign(
          updates,
          await resolveTagUpdates(patch.tagNames, tagProjectId),
        );
      }
      return updates;
    },
    [
      buildDateTaskUpdate,
      draftTask?.project_id,
      resolveTagUpdates,
      task?.project_id,
    ],
  );

  const handleSubmitAndCloseIntent = useCallback(
    async (descriptionOverride?: string) => {
      if (!task) return;

      if (!effectiveTaskId) {
        if (descriptionOverride !== undefined) {
          applyLocalDraftUpdate({ description: descriptionOverride });
        }
        await handleDraftSubmitIntent(
          descriptionOverride !== undefined
            ? { description: descriptionOverride }
            : {},
        );
        return;
      }

      const updates: Record<string, unknown> = {};
      let finalTitle = editTitle || task.title;
      if (editTitle.includes("/")) {
        const patch = buildSlashFormPatch(editTitle);
        finalTitle = patch.title;
        Object.assign(updates, await buildSlashUpdates(patch, editTitle));
      }

      const normalizedTitle = normalizeTaskTitle(finalTitle);
      if (!normalizedTitle) {
        toast.error("Task title is required.");
        return;
      }

      updates.title = normalizedTitle;
      updates.description =
        descriptionOverride !== undefined
          ? descriptionOverride
          : editDescription;

      if (debounceRef.current) {
        clearTimeout(debounceRef.current);
        debounceRef.current = null;
      }

      const updated = await immediateUpdate(updates);
      if (!updated) return;
      setEditingTitle(false);
      handleDialogOpenChange(false);
    },
    [
      applyLocalDraftUpdate,
      buildSlashFormPatch,
      buildSlashUpdates,
      editDescription,
      editTitle,
      effectiveTaskId,
      handleDialogOpenChange,
      handleDraftSubmitIntent,
      immediateUpdate,
      task,
      debounceRef,
      setEditingTitle,
    ],
  );

  const handleTitleChange = useCallback(
    (val: string) => {
      setEditTitle(val);
      if (effectiveTaskId) debouncedUpdate({ title: val });
      else applyLocalDraftUpdate({ title: val });
    },
    [applyLocalDraftUpdate, debouncedUpdate, effectiveTaskId, setEditTitle],
  );

  const handleTitleBlur = useCallback(() => {
    void (async () => {
      if (!effectiveTaskId && draftSuppressTitleBlurRef.current) {
        draftSuppressTitleBlurRef.current = false;
        setEditingTitle(false);
        return;
      }

      const updates: Record<string, unknown> = {};
      if (editTitle.includes("/")) {
        const patch = buildSlashFormPatch(editTitle);
        if (patch.title !== editTitle) {
          setEditTitle(patch.title);
        }
        Object.assign(updates, await buildSlashUpdates(patch, editTitle));
      }

      if (!effectiveTaskId) {
        if (Object.keys(updates).length > 0) {
          draftSlashUpdatesRef.current = {
            ...draftSlashUpdatesRef.current,
            ...updates,
          };
          applyLocalDraftUpdate(updates);
        }
      } else if (Object.keys(updates).length > 0) {
        await immediateUpdate(updates);
      }
      setEditingTitle(false);
    })();
  }, [
    applyLocalDraftUpdate,
    buildSlashFormPatch,
    buildSlashUpdates,
    editTitle,
    effectiveTaskId,
    immediateUpdate,
    setEditTitle,
    setEditingTitle,
    draftSuppressTitleBlurRef,
    draftSlashUpdatesRef,
  ]);

  const handleTitleSubmitIntent = useCallback(() => {
    void handleSubmitAndCloseIntent();
  }, [handleSubmitAndCloseIntent]);

  const handleParseSlashCommands = useCallback(
    (text: string, selection?: CommandCandidateSelection) => {
      if (!text.includes("/")) return text;
      const patch = buildSlashFormPatch(text, true, selection);
      const pendingSlashUpdates = (async () => {
        const updates = await buildSlashUpdates(patch, text);
        if (!effectiveTaskId) {
          draftSlashUpdatesRef.current = {
            ...draftSlashUpdatesRef.current,
            ...updates,
          };
        }
        if (Object.keys(updates).length > 0) {
          if (effectiveTaskId) {
            await immediateUpdate(updates);
          } else {
            applyLocalDraftUpdate(updates);
          }
        }
        return updates;
      })();
      if (!effectiveTaskId) {
        let trackedSlashUpdates: Promise<Record<string, unknown>> | null = null;
        trackedSlashUpdates = pendingSlashUpdates.finally(() => {
          if (draftSlashUpdatePromiseRef.current === trackedSlashUpdates) {
            draftSlashUpdatePromiseRef.current = null;
          }
        });
        draftSlashUpdatePromiseRef.current = trackedSlashUpdates;
      }
      return patch.title;
    },
    [
      applyLocalDraftUpdate,
      buildSlashFormPatch,
      buildSlashUpdates,
      effectiveTaskId,
      immediateUpdate,
      draftSlashUpdatePromiseRef,
      draftSlashUpdatesRef,
    ],
  );

  return {
    handleDialogOpenChange,
    handleSubmitAndCloseIntent,
    handleTitleChange,
    handleTitleBlur,
    handleTitleSubmitIntent,
    handleParseSlashCommands,
  };
}
