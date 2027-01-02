"use client";

import { useCallback, useMemo } from "react";
import { toast } from "sonner";

import {
  taskApi,
  type RecurringOccurrenceContext,
  type RecurringOccurrenceMutationMode,
  type Tag,
  type Task,
} from "@/lib/task-api";
import { type LinkDisplayMode } from "@/components/editor/task-description-editor";
import {
  buildAutoEstimateTaskPatch,
  normalizeTaskTitle,
} from "@/components/tasks/task-form-utils";
import {
  hasExplicitTimeComponent,
  toLocalDateTimeInputValue,
  toTaskDatePayloadValue,
} from "@/lib/date-time";
import {
  createTaskCompletionUndoEntry,
  dispatchTaskCompletionUndoBatch,
  isTaskCompletionTransition,
} from "@/lib/task-completion-undo";
import {
  buildTaskDescriptionLinkDisplayModeMetadata,
  getTaskDescriptionLinkDisplayModes,
} from "@/components/tasks/task-detail/task-detail-utils";

/**
 * タスク詳細モーダルの作成・更新（書き込み）エンジンをまとめた hook。
 * state と ref は呼び出し側が所有し、setter / ref を受け取る。
 * 挙動は元の TaskDetailModal と完全一致させている。
 */
export function useTaskPersistence({
  taskId,
  effectiveTaskId,
  task,
  draftTask,
  activeOccurrenceContext,
  statusOccurrenceContext,
  editTitle,
  draftTagIds,
  setTask,
  setEditTitle,
  setEditDescription,
  setEditEstHours,
  setDraftTagIds,
  setCreatedTaskId,
  setTags,
  setOccurrenceStatusOverride,
  setOccurrenceDateOverride,
  onTaskUpdated,
  onNewTaskKept,
  debounceRef,
  draftCreatePromiseRef,
  draftCreateGenerationRef,
  draftCreatedTaskIdRef,
  draftLifecycleRef,
  lifecycleGenerationRef,
  taskMetadataRef,
}: {
  taskId: string | null;
  effectiveTaskId: string | null;
  task: Task | null;
  draftTask?: Partial<Task> | null;
  activeOccurrenceContext: RecurringOccurrenceContext | null;
  statusOccurrenceContext?: RecurringOccurrenceContext | null;
  editTitle: string;
  draftTagIds: string[];
  setTask: React.Dispatch<React.SetStateAction<Task | null>>;
  setEditTitle: React.Dispatch<React.SetStateAction<string>>;
  setEditDescription: React.Dispatch<React.SetStateAction<string>>;
  setEditEstHours: React.Dispatch<React.SetStateAction<string>>;
  setDraftTagIds: React.Dispatch<React.SetStateAction<string[]>>;
  setCreatedTaskId: React.Dispatch<React.SetStateAction<string | null>>;
  setTags: React.Dispatch<React.SetStateAction<Tag[]>>;
  setOccurrenceStatusOverride: (status: string | null) => void;
  setOccurrenceDateOverride: React.Dispatch<
    React.SetStateAction<{ start_at: string | null; end_at: string | null } | null>
  >;
  onTaskUpdated: (task?: Task | null) => void;
  onNewTaskKept?: () => void;
  debounceRef: React.MutableRefObject<ReturnType<typeof setTimeout> | null>;
  draftCreatePromiseRef: React.MutableRefObject<Promise<Task | null> | null>;
  draftCreateGenerationRef: React.MutableRefObject<number | null>;
  draftCreatedTaskIdRef: React.MutableRefObject<string | null>;
  draftLifecycleRef: React.MutableRefObject<number>;
  lifecycleGenerationRef: React.MutableRefObject<number>;
  taskMetadataRef: React.MutableRefObject<Record<string, unknown>>;
}) {
  const isCurrentLifecycle = useCallback(
    (generation: number) => lifecycleGenerationRef.current === generation,
    [lifecycleGenerationRef],
  );
  const occurrenceContextForStatus =
    statusOccurrenceContext === undefined
      ? activeOccurrenceContext
      : statusOccurrenceContext;

  const applyLocalDraftUpdate = useCallback((data: Record<string, unknown>) => {
    setTask((prev) => (prev ? ({ ...prev, ...data } as Task) : prev));
    if (typeof data.title === "string") setEditTitle(data.title);
    if (typeof data.description === "string")
      setEditDescription(data.description);
    if (data.description === null) setEditDescription("");
    if ("estimated_hours" in data) {
      const hours = data.estimated_hours;
      setEditEstHours(
        typeof hours === "number" && Number.isFinite(hours)
          ? String(hours)
          : "",
      );
    }
    if (Array.isArray(data.tag_ids)) {
      setDraftTagIds(
        data.tag_ids.filter(
          (value): value is string => typeof value === "string",
        ),
      );
    }
  }, [setDraftTagIds, setEditDescription, setEditEstHours, setEditTitle, setTask]);

  const saveTaskUpdate = useCallback(
    (
      taskId: string,
      data: Record<string, unknown>,
      currentProjectId?: string | null,
    ) => {
      const nextProjectId =
        typeof data.project_id === "string" ? data.project_id : null;
      return nextProjectId && nextProjectId !== currentProjectId
        ? taskApi.moveTask(taskId, data)
        : taskApi.updateTask(taskId, data);
    },
    [],
  );

  const createFromDraft = useCallback(
    async (overrides: Record<string, unknown> = {}) => {
      const lifecycleGeneration = lifecycleGenerationRef.current;
      if (
        draftCreatePromiseRef.current &&
        draftCreateGenerationRef.current === lifecycleGeneration
      ) {
        return draftCreatePromiseRef.current;
      }
      if (draftCreatedTaskIdRef.current) {
        if (Object.keys(overrides).length === 0) return null;
        const updatePayload = { ...overrides };
        if (typeof updatePayload.title === "string") {
          const normalizedOverrideTitle = normalizeTaskTitle(
            updatePayload.title,
          );
          if (!normalizedOverrideTitle) return null;
          updatePayload.title = normalizedOverrideTitle;
        }
        return saveTaskUpdate(
          draftCreatedTaskIdRef.current,
          updatePayload,
          task?.project_id || draftTask?.project_id || null,
        );
      }

      const titleSource =
        typeof overrides.title === "string"
          ? overrides.title
          : editTitle || task?.title || "";
      const normalizedTitle = normalizeTaskTitle(titleSource);
      const projectId =
        (typeof overrides.project_id === "string"
          ? overrides.project_id
          : task?.project_id || draftTask?.project_id) || "";
      if (!normalizedTitle || !projectId) return null;
      const rawStartAt =
        overrides.start_at !== undefined
          ? (overrides.start_at as string | null)
          : task?.start_at || null;
      const rawEndAt =
        overrides.end_at !== undefined
          ? (overrides.end_at as string | null)
          : task?.end_at || null;
      const payloadAllDay =
        overrides.all_day !== undefined
          ? Boolean(overrides.all_day)
          : task?.all_day === true;

      const payload: Record<string, unknown> = {
        project_id: projectId,
        title: normalizedTitle,
        description:
          overrides.description !== undefined
            ? overrides.description
            : task?.description || null,
        status:
          typeof overrides.status === "string"
            ? overrides.status
            : task?.status || "open",
        priority:
          typeof overrides.priority === "string"
            ? overrides.priority
            : task?.priority || "medium",
        start_at: toTaskDatePayloadValue(rawStartAt, { allDay: payloadAllDay }),
        end_at: toTaskDatePayloadValue(rawEndAt, { allDay: payloadAllDay }),
        all_day: payloadAllDay,
        reminder_offsets:
          overrides.reminder_offsets !== undefined
            ? overrides.reminder_offsets
            : task?.reminder_offsets || [],
        notifications_enabled:
          overrides.notifications_enabled !== undefined
            ? Boolean(overrides.notifications_enabled)
            : task?.notifications_enabled !== false,
        auto_close_on_due:
          overrides.auto_close_on_due !== undefined
            ? Boolean(overrides.auto_close_on_due)
            : task?.auto_close_on_due === true ||
                draftTask?.auto_close_on_due === true,
        tag_ids:
          overrides.tag_ids !== undefined ? overrides.tag_ids : draftTagIds,
        parent_task_id:
          overrides.parent_task_id !== undefined
            ? overrides.parent_task_id
            : task?.parent_task_id || null,
      };
      Object.assign(
        payload,
        buildAutoEstimateTaskPatch({
          startAt: (payload.start_at as string | null | undefined) ?? null,
          endAt: (payload.end_at as string | null | undefined) ?? null,
          currentEstimatedHours:
            task?.estimated_hours ?? draftTask?.estimated_hours ?? null,
          currentMetadata:
            task?.metadata ??
            (draftTask?.metadata as Record<string, unknown> | undefined) ??
            {},
          forceAuto: !task && draftTask?.estimated_hours == null,
        }),
      );

      const createPromise = (async () => {
        const draftLifecycleToken = draftLifecycleRef.current;
        const created = await taskApi.createTask(payload);
        if (
          !isCurrentLifecycle(lifecycleGeneration) ||
          (!taskId && draftLifecycleToken !== draftLifecycleRef.current)
        ) {
          return null;
        }
        draftCreatedTaskIdRef.current = created.id;
        setCreatedTaskId(created.id);
        setTask(created);
        setEditTitle(created.title);
        onNewTaskKept?.();
        onTaskUpdated(created);
        if (created.project_id) {
          try {
            const tagList = await taskApi.listTags(created.project_id);
            if (isCurrentLifecycle(lifecycleGeneration)) setTags(tagList);
          } catch (err) {
            console.error("タグ取得失敗:", err);
          }
        }
        return created;
      })();
      draftCreatePromiseRef.current = createPromise;
      draftCreateGenerationRef.current = lifecycleGeneration;
      try {
        return await createPromise;
      } finally {
        if (draftCreatePromiseRef.current === createPromise) {
          draftCreatePromiseRef.current = null;
          draftCreateGenerationRef.current = null;
        }
      }
    },
    [
      draftTagIds,
      draftTask,
      editTitle,
      isCurrentLifecycle,
      lifecycleGenerationRef,
      onNewTaskKept,
      onTaskUpdated,
      saveTaskUpdate,
      task,
      taskId,
      draftCreateGenerationRef,
      draftCreatePromiseRef,
      draftCreatedTaskIdRef,
      draftLifecycleRef,
      setCreatedTaskId,
      setEditTitle,
      setTags,
      setTask,
    ],
  );

  const ensureTaskId = useCallback(async () => {
    const lifecycleGeneration = lifecycleGenerationRef.current;
    const createdTaskId = (await createFromDraft())?.id ?? null;
    if (!isCurrentLifecycle(lifecycleGeneration)) return null;
    return createdTaskId ?? draftCreatedTaskIdRef.current;
  }, [
    createFromDraft,
    draftCreatedTaskIdRef,
    isCurrentLifecycle,
    lifecycleGenerationRef,
  ]);

  const debouncedUpdate = useCallback(
    (data: Record<string, unknown>) => {
      if (!effectiveTaskId) {
        applyLocalDraftUpdate(data);
        return;
      }
      const updateTaskId = effectiveTaskId;
      const lifecycleGeneration = lifecycleGenerationRef.current;
      if (debounceRef.current) clearTimeout(debounceRef.current);
      debounceRef.current = setTimeout(async () => {
        debounceRef.current = null;
        if (!isCurrentLifecycle(lifecycleGeneration)) return;
        try {
          const updated = await saveTaskUpdate(
            updateTaskId,
            data,
            task?.project_id ?? null,
          );
          if (!isCurrentLifecycle(lifecycleGeneration)) return;
          setTask(updated);
          onTaskUpdated(updated);
        } catch (err) {
          if (isCurrentLifecycle(lifecycleGeneration)) {
            console.error("更新失敗:", err);
          }
        }
      }, 500);
    },
    [
      applyLocalDraftUpdate,
      effectiveTaskId,
      isCurrentLifecycle,
      lifecycleGenerationRef,
      onTaskUpdated,
      saveTaskUpdate,
      task?.project_id,
      debounceRef,
      setTask,
    ],
  );

  const immediateUpdate = useCallback(
    async (data: Record<string, unknown>) => {
      if (!effectiveTaskId) {
        if (data.project_move_tree === true && typeof data.project_id === "string") {
          applyLocalDraftUpdate({ project_id: data.project_id, parent_task_id: null, tag_ids: [], tags: [] });
          setTags([]);
          const generation = lifecycleGenerationRef.current;
          void taskApi.listTags(data.project_id).then((nextTags) => {
            if (isCurrentLifecycle(generation)) setTags(nextTags);
          }).catch(() => {});
        } else {
          applyLocalDraftUpdate(data);
        }
        return null;
      }
      const updateTaskId = effectiveTaskId;
      const lifecycleGeneration = lifecycleGenerationRef.current;
      try {
        const previousTask = task;
        if (
          task?.has_recurrence &&
          occurrenceContextForStatus?.start_at &&
          typeof data.status === "string"
        ) {
          const result = await taskApi.updateOccurrenceStatus(updateTaskId, {
            occurrence_id: occurrenceContextForStatus.occurrence_id ?? null,
            occurrence_start_at: occurrenceContextForStatus.start_at,
            occurrence_end_at: occurrenceContextForStatus.end_at ?? null,
            original_start_at:
              occurrenceContextForStatus.original_start_at ?? null,
            status: data.status,
          });
          if (!isCurrentLifecycle(lifecycleGeneration)) return null;
          const nextStatus = String(result.occurrence?.status ?? data.status);
          setOccurrenceStatusOverride(nextStatus);
          setTask((prev) =>
            prev ? { ...prev, status: nextStatus } : prev,
          );
          const updatedTask = task
            ? {
                ...task,
                status: nextStatus,
                effective_occurrence_status: nextStatus,
              }
            : null;
          onTaskUpdated(updatedTask ?? undefined);
          return updatedTask;
        }

        const updated = await saveTaskUpdate(
          updateTaskId,
          data,
          task?.project_id ?? null,
        );
        if (!isCurrentLifecycle(lifecycleGeneration)) return null;
        // PATCH returns the updated row, not the full task detail. Keep the
        // loaded descendants visible immediately after an atomic tree move.
        const moveTree = data.project_move_tree === true &&
          updated.project_id !== previousTask?.project_id;
        const rebaseChild = (child: Task): Task => ({
          ...child,
          project_id: updated.project_id,
          project_name: updated.project_name,
          ...(child.subtasks ? { subtasks: child.subtasks.map(rebaseChild) } : {}),
        });
        const nextTask = moveTree && previousTask
          ? {
              ...previousTask,
              ...updated,
              project_name: updated.project_name,
              subtasks: updated.subtasks ?? previousTask.subtasks?.map(rebaseChild),
            }
          : updated;
        setTask(nextTask);
        onTaskUpdated(nextTask);
        if (moveTree && updated.project_id) {
          setTags([]);
          try {
            const nextTags = await taskApi.listTags(updated.project_id);
            if (isCurrentLifecycle(lifecycleGeneration)) setTags(nextTags);
          } catch {
            // The move has already succeeded; tag loading can be retried separately.
          }
        }
        if (
          previousTask &&
          typeof data.status === "string" &&
          isTaskCompletionTransition(previousTask.status, data.status)
        ) {
          dispatchTaskCompletionUndoBatch({
            entries: [createTaskCompletionUndoEntry(previousTask)],
          });
        }
        return updated;
      } catch (err) {
        if (isCurrentLifecycle(lifecycleGeneration)) {
          console.error("更新失敗:", err);
            if (typeof data.project_id === "string") {
              toast.error(err instanceof Error ? err.message : "プロジェクトを変更できませんでした");
            }
        }
        return null;
      }
    },
    [
      applyLocalDraftUpdate,
      effectiveTaskId,
      isCurrentLifecycle,
      occurrenceContextForStatus,
      lifecycleGenerationRef,
      onTaskUpdated,
      saveTaskUpdate,
      task,
      setOccurrenceStatusOverride,
      setTask,
      setTags,
    ],
  );

  const descriptionLinkDisplayModes = useMemo(
    () => getTaskDescriptionLinkDisplayModes(task?.metadata),
    [task?.metadata],
  );

  const handleDescriptionLinkDisplayModeChange = useCallback(
    (url: string, mode: LinkDisplayMode) => {
      const metadata = buildTaskDescriptionLinkDisplayModeMetadata({
        metadata: taskMetadataRef.current,
        url,
        mode,
      });
      taskMetadataRef.current = metadata;

      if (!effectiveTaskId) {
        applyLocalDraftUpdate({ metadata });
        return;
      }
      const updateTaskId = effectiveTaskId;
      const lifecycleGeneration = lifecycleGenerationRef.current;

      void (async () => {
        try {
          const updated = await saveTaskUpdate(
            updateTaskId,
            { metadata },
            task?.project_id ?? null,
          );
          if (!isCurrentLifecycle(lifecycleGeneration)) return;
          setTask({ ...updated, metadata: taskMetadataRef.current });
          onTaskUpdated(updated);
        } catch (err) {
          if (isCurrentLifecycle(lifecycleGeneration)) {
            console.error("URL表示方式の保存に失敗:", err);
          }
        }
      })();
    },
    [
      applyLocalDraftUpdate,
      effectiveTaskId,
      isCurrentLifecycle,
      lifecycleGenerationRef,
      onTaskUpdated,
      saveTaskUpdate,
      task?.project_id,
      setTask,
      taskMetadataRef,
    ],
  );

  const buildDateTaskUpdate = useCallback(
    (partial: {
      start_at?: string | null;
      end_at?: string | null;
      all_day?: boolean;
    }) => {
      const nextStartAt =
        partial.start_at !== undefined
          ? partial.start_at
          : (toLocalDateTimeInputValue(task?.start_at, {
              allDay: task?.all_day,
            }) ?? null);
      const nextEndAt =
        partial.end_at !== undefined
          ? partial.end_at
          : (toLocalDateTimeInputValue(task?.end_at, {
              allDay: task?.all_day,
            }) ?? null);
      const nextAllDay =
        partial.all_day !== undefined
          ? partial.all_day
          : (!!nextStartAt || !!nextEndAt) &&
            !hasExplicitTimeComponent(nextStartAt) &&
            !hasExplicitTimeComponent(nextEndAt);
      const dateUpdate: Record<string, string | null | boolean> = {};
      const hasDateChange =
        partial.start_at !== undefined || partial.end_at !== undefined;
      if (partial.start_at !== undefined)
        dateUpdate.start_at = toTaskDatePayloadValue(partial.start_at, {
          allDay: nextAllDay,
        });
      if (partial.end_at !== undefined)
        dateUpdate.end_at = toTaskDatePayloadValue(partial.end_at, {
          allDay: nextAllDay,
        });
      if (partial.all_day !== undefined || hasDateChange) {
        dateUpdate.all_day = nextAllDay;
      }
      return {
        ...dateUpdate,
        ...buildAutoEstimateTaskPatch({
          startAt: nextStartAt,
          endAt: nextEndAt,
          allDay: nextAllDay,
          currentEstimatedHours: task?.estimated_hours ?? null,
          currentMetadata: task?.metadata,
        }),
      };
    },
    [task],
  );

  const moveOccurrenceDateRange = useCallback(
    async (
      values: { startAt: string | null; endAt: string | null },
      mode: RecurringOccurrenceMutationMode = "single",
    ) => {
      if (!effectiveTaskId || !activeOccurrenceContext?.start_at) return;
      const updateTaskId = effectiveTaskId;
      const lifecycleGeneration = lifecycleGenerationRef.current;
      const occurrenceAllDay =
        activeOccurrenceContext.all_day ?? task?.all_day ?? false;
      const nextStartAt =
        toTaskDatePayloadValue(values.startAt, { allDay: occurrenceAllDay }) ??
        activeOccurrenceContext.start_at;
      const nextEndAt = toTaskDatePayloadValue(values.endAt, {
        allDay: occurrenceAllDay,
      });
      try {
        const result = await taskApi.moveOccurrence(updateTaskId, {
          occurrence_id: activeOccurrenceContext.occurrence_id ?? null,
          occurrence_start_at: activeOccurrenceContext.start_at,
          occurrence_end_at: activeOccurrenceContext.end_at ?? null,
          original_start_at: activeOccurrenceContext.original_start_at ?? null,
          next_start_at: nextStartAt,
          next_end_at: nextEndAt,
          status: activeOccurrenceContext.status ?? task?.status ?? null,
          all_day: occurrenceAllDay,
          mode,
        });
        if (!isCurrentLifecycle(lifecycleGeneration)) return;
        setOccurrenceDateOverride({
          start_at: result.occurrence?.start_at ?? nextStartAt,
          end_at: result.occurrence?.end_at ?? nextEndAt,
        });
        onTaskUpdated(
          task
            ? {
                ...task,
                effective_start_at:
                  result.occurrence?.start_at ?? nextStartAt,
                effective_end_at:
                  result.occurrence?.end_at ?? nextEndAt,
              }
            : undefined,
        );
      } catch (err) {
        if (isCurrentLifecycle(lifecycleGeneration)) {
          console.error("繰り返し発生日時の更新に失敗:", err);
        }
      }
    },
    [
      activeOccurrenceContext,
      effectiveTaskId,
      isCurrentLifecycle,
      lifecycleGenerationRef,
      onTaskUpdated,
      task,
      setOccurrenceDateOverride,
    ],
  );

  return {
    applyLocalDraftUpdate,
    saveTaskUpdate,
    createFromDraft,
    ensureTaskId,
    debouncedUpdate,
    immediateUpdate,
    descriptionLinkDisplayModes,
    handleDescriptionLinkDisplayModeChange,
    buildDateTaskUpdate,
    moveOccurrenceDateRange,
  };
}
