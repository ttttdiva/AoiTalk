import { normalizeTaskAgentMetadata } from "@/lib/task-agent-assignees";
import { measureTaskApi } from "@/lib/server/task-api-measure";
import { NextRequest, NextResponse } from "next/server";
import { db } from "@/db";
import {
  tasks,
  taskAssignees,
  taskTags,
  tags,
  users,
  timeEntries,
  taskRecurrenceRules,
  taskOccurrences,
  taskRecurrenceScheduleSegments,
  projects,
} from "@/db/schema";
import { eq, and, isNull, isNotNull, inArray, min, sql } from "drizzle-orm";
import { getSession } from "@/lib/auth";
import { isClosedTaskStatus, normalizeTaskStatus } from "@/lib/task-status";
import { enqueueAutoSyncGoogleCalendarForTask } from "@/lib/server/google-calendar-auto-sync";
import { computeOccurrenceCandidatesInRange } from "@/lib/recurrence-preview";
import {
  applyOccurrenceDuration,
  getOccurrenceDurationMs,
} from "@/lib/recurrence-schedule";
import {
  applyRecurrenceScheduleSegment,
  getRecurrenceSegmentEnvelopeMs,
  type RecurrenceScheduleSegment,
} from "@/lib/recurrence-schedule-segments";
import {
  calculateTimerDurationSeconds,
  dbTimestampToLocalDate,
  localDateToDbTimestampDate,
  serializeDbTimestamp,
  serializeTimerTimestamp,
  timerDurationSecondsSql,
  toDbLocalTimestamp,
  type DbTimestampValue,
} from "@/lib/server/db-time";
import {
  canWriteProjectId,
  canReadProjectId,
  extractProjectColor,
  getParticipatingProjectIds,
  normalizeOptionalUuid,
  isDateOnlyTaskInput,
  parseTaskWallClockDate,
  normalizeTaskTitle,
  resolveProjectTagIds,
  resolveReadScope,
  TaskBrowseScopeError,
  stripGoogleCalendarMetadata,
  taskToSnake,
} from "@/lib/server/task-route-utils";

import { getTaskNotificationsDefaultEnabled } from "@/lib/user-settings";
import { estimateOccurrenceCount, parseRrule } from "@/lib/recurrence-rrule";
import {
  isRecurrenceOverrideSourceKind,
  isRecurrenceSkipSourceKind,
  resolveOccurrenceOriginalStartAt,
} from "@/lib/recurrence-exceptions";
import {
  chooseEarliestOpenOccurrence,
  occurrenceOverlapsRange,
  shouldIncludeTaskScheduleOccurrence,
} from "@/lib/task-list-effective-occurrence";
import { jsonWithConditional } from "@/lib/server/http-cache";
import { lockTaskProjectIds } from "@/lib/server/project-move-dependency-invariant";
import {
  enqueueKnowledgeCaptureForCompletion,
  recordTaskActivity,
} from "@/lib/server/knowledge-capture-enqueue";
import {
  assertTaskDocsNodeLinkAllowed,
  assertTaskProjectAccessInTransaction,
  assertTaskDocsNodeLinkAllowedInTransaction,
  TaskDocsNodeInvariantError,
  TaskProjectAccessInvariantError,
} from "@/lib/server/task-docs-node-invariant";
import {
  currentUserLiveTimerCondition,
  todayTaskListCondition,
} from "@/lib/server/home-today-query";

const TASK_LIST_OCCURRENCE_LOOKAHEAD_DAYS = 366;

class TaskParentProjectInvariantError extends Error {
  constructor(
    readonly status: number,
    message: string,
  ) {
    super(message);
    this.name = "TaskParentProjectInvariantError";
  }
}

function serializeAutoCloseOnDue(
  row: typeof tasks.$inferSelect,
  result: Record<string, unknown>,
): Record<string, unknown> {
  result.auto_close_on_due = row.autoCloseOnDue === true;
  return result;
}

type TaskListRow = typeof tasks.$inferSelect;
type TaskRecurrenceRow = typeof taskRecurrenceRules.$inferSelect;

type EffectiveOccurrence = {
  id: string | null;
  startAt: DbTimestampValue;
  endAt: DbTimestampValue;
  allDay: boolean;
  status: string | null;
  sourceKind: string | null;
  originalStartAt: string | null;
};

function addDays(date: Date, days: number): Date {
  const next = new Date(date);
  next.setDate(next.getDate() + days);
  return next;
}

function toLocalTimestampKey(value: DbTimestampValue): string {
  return serializeDbTimestamp(value)?.replace(/[-:]/g, "") ?? "";
}

function serializeTaskListTimestamp(
  value: DbTimestampValue,
  allDay: boolean,
): string | null {
  const serialized = serializeDbTimestamp(value);
  return allDay && serialized ? serialized.slice(0, 10) : serialized;
}

function occurrenceKey(taskId: string, value: DbTimestampValue): string {
  return `${taskId}:${toLocalTimestampKey(value)}`;
}

async function resolveTaskListEffectiveOccurrences(
  taskRows: TaskListRow[],
  recurrenceRows: TaskRecurrenceRow[],
): Promise<Map<string, EffectiveOccurrence>> {
  if (taskRows.length === 0 || recurrenceRows.length === 0) {
    return new Map();
  }

  const recurrenceByTask = new Map(
    recurrenceRows.map((row) => [row.taskId, row]),
  );
  const recurrenceTaskIds = [...recurrenceByTask.keys()];
  const taskById = new Map(taskRows.map((task) => [task.id, task]));
  const rangeStart = new Date();
  rangeStart.setHours(0, 0, 0, 0);
  const rangeEnd = addDays(rangeStart, TASK_LIST_OCCURRENCE_LOOKAHEAD_DAYS);

  const storedRows =
    recurrenceTaskIds.length === 0
      ? []
      : await db
          .select()
          .from(taskOccurrences)
          .where(
            and(
              inArray(taskOccurrences.taskId, recurrenceTaskIds),
              isNull(taskOccurrences.deletedAt),
            ),
          );

  const segmentRows =
    recurrenceTaskIds.length === 0
      ? []
      : await db
          .select({
            taskId: taskRecurrenceScheduleSegments.taskId,
            effectiveFrom: taskRecurrenceScheduleSegments.effectiveFrom,
            startOffsetSeconds:
              taskRecurrenceScheduleSegments.startOffsetSeconds,
            endOffsetSeconds: taskRecurrenceScheduleSegments.endOffsetSeconds,
            allDay: taskRecurrenceScheduleSegments.allDay,
          })
          .from(taskRecurrenceScheduleSegments)
          .where(
            inArray(taskRecurrenceScheduleSegments.taskId, recurrenceTaskIds),
          );
  const segmentsByTask = new Map<string, RecurrenceScheduleSegment[]>();
  for (const row of segmentRows) {
    const segments = segmentsByTask.get(row.taskId) ?? [];
    segments.push({
      effectiveFrom: row.effectiveFrom,
      startOffsetSeconds: row.startOffsetSeconds ?? 0,
      endOffsetSeconds: row.endOffsetSeconds ?? 0,
      allDay: row.allDay ?? false,
    });
    segmentsByTask.set(row.taskId, segments);
  }
  const legacyCanonicalByTask = new Map<string, Map<number, Date>>();
  for (const [taskId, rule] of recurrenceByTask) {
    const task = taskById.get(taskId);
    const taskStart = task
      ? dbTimestampToLocalDate(task.startAt ?? task.endAt)
      : null;
    if (!task || !taskStart) continue;
    const durationMs =
      task.startAt && task.endAt
        ? (getOccurrenceDurationMs(task.startAt, task.endAt) ?? 0)
        : 0;
    const paddingMs = getRecurrenceSegmentEnvelopeMs(
      segmentsByTask.get(taskId) ?? [],
    );
    const parsed = parseRrule(rule.rrule);
    const candidates = computeOccurrenceCandidatesInRange(
      taskStart,
      {
        freq: parsed.freq,
        interval: parsed.interval,
        byDay: parsed.byDay,
        skipWeekend: rule.skipWeekend ?? false,
        skipHoliday: rule.skipHoliday ?? false,
        skipMode: rule.skipMode ?? "shift_forward",
        endCount: rule.endCount ?? null,
        endDate: rule.endDate ? serializeDbTimestamp(rule.endDate) : null,
      },
      new Date(rangeStart.getTime() - durationMs - paddingMs - 14 * 86400000),
      new Date(rangeEnd.getTime() + durationMs + paddingMs + 14 * 86400000),
      20000,
    );
    const byActual = new Map<number, Date>();
    for (const candidate of candidates) {
      if (!byActual.has(candidate.occurrenceStart.getTime())) {
        byActual.set(
          candidate.occurrenceStart.getTime(),
          candidate.canonicalStart,
        );
      }
    }
    legacyCanonicalByTask.set(taskId, byActual);
  }

  const occurrenceMaps = new Map<string, Map<string, EffectiveOccurrence>>();
  const hiddenOccurrences = new Set<string>();
  const explicitCanonicalOccurrences = new Set<string>();

  const setOccurrence = (
    taskId: string,
    key: string,
    occurrence: EffectiveOccurrence,
  ) => {
    const map = occurrenceMaps.get(taskId) ?? new Map();
    if (!map.has(key)) {
      map.set(key, occurrence);
      occurrenceMaps.set(taskId, map);
    }
  };
  const removeCanonicalOccurrences = (taskId: string, canonicalKey: string) => {
    const map = occurrenceMaps.get(taskId);
    if (!map) return;
    for (const [key, occurrence] of map) {
      if (
        occurrence.originalStartAt &&
        occurrenceKey(taskId, occurrence.originalStartAt) === canonicalKey
      ) {
        map.delete(key);
      }
    }
  };

  for (const row of storedRows) {
    const task = taskById.get(row.taskId);
    if (!task) continue;
    const rowStartAt = dbTimestampToLocalDate(row.startAt);
    const rowEndAt = dbTimestampToLocalDate(row.endAt);
    if (!rowStartAt) continue;

    let originalStartAt = row.originalStartAt
      ? dbTimestampToLocalDate(row.originalStartAt)
      : dbTimestampToLocalDate(
          resolveOccurrenceOriginalStartAt(row.sourceKind, rowStartAt),
        );
    if (
      row.originalStartAt === null &&
      !isRecurrenceOverrideSourceKind(row.sourceKind) &&
      !isRecurrenceSkipSourceKind(row.sourceKind)
    ) {
      originalStartAt =
        legacyCanonicalByTask.get(row.taskId)?.get(rowStartAt.getTime()) ??
        originalStartAt;
    }
    const originalKey = originalStartAt
      ? occurrenceKey(row.taskId, originalStartAt)
      : null;

    if (originalKey && isRecurrenceSkipSourceKind(row.sourceKind)) {
      if (explicitCanonicalOccurrences.has(originalKey)) continue;
      hiddenOccurrences.add(originalKey);
      removeCanonicalOccurrences(row.taskId, originalKey);
      continue;
    }
    if (originalKey && isRecurrenceOverrideSourceKind(row.sourceKind)) {
      explicitCanonicalOccurrences.add(originalKey);
      hiddenOccurrences.delete(originalKey);
      removeCanonicalOccurrences(row.taskId, originalKey);
    }
    if (originalKey && isClosedTaskStatus(row.status)) {
      hiddenOccurrences.add(originalKey);
    }

    const isExplicitException =
      isRecurrenceOverrideSourceKind(row.sourceKind) ||
      isRecurrenceSkipSourceKind(row.sourceKind);
    const hasCanonicalIdentity = row.originalStartAt !== null;
    const segmentResult =
      !isExplicitException && !hasCanonicalIdentity && originalStartAt
        ? applyRecurrenceScheduleSegment({
            canonicalStart: originalStartAt,
            canonicalEnd: (() => {
              const durationMs =
                task.startAt && task.endAt
                  ? getOccurrenceDurationMs(task.startAt, task.endAt)
                  : null;
              return durationMs !== null
                ? new Date(originalStartAt.getTime() + durationMs)
                : rowEndAt;
            })(),
            baseAllDay: row.allDay ?? task.allDay ?? false,
            segments: segmentsByTask.get(row.taskId) ?? [],
          })
        : null;
    const rowAlreadyApplied =
      segmentResult !== null &&
      rowStartAt.getTime() === segmentResult.startAt.getTime() &&
      (row.allDay ?? false) === segmentResult.allDay &&
      (!segmentResult.endAt ||
        rowEndAt?.getTime() === segmentResult.endAt.getTime());
    const actualStartAt = rowAlreadyApplied
      ? rowStartAt
      : (segmentResult?.startAt ?? rowStartAt);
    const actualEndAt = rowAlreadyApplied
      ? rowEndAt
      : (segmentResult?.endAt ?? rowEndAt);
    const actualAllDay = rowAlreadyApplied
      ? (row.allDay ?? task.allDay ?? false)
      : (segmentResult?.allDay ?? row.allDay ?? task.allDay ?? false);

    if (
      !shouldIncludeTaskScheduleOccurrence({
        start: actualStartAt,
        end: actualEndAt,
        status: row.status,
        rangeStart,
        rangeEnd,
      })
    ) {
      continue;
    }

    const actualKey = occurrenceKey(row.taskId, actualStartAt);
    setOccurrence(row.taskId, originalKey ?? actualKey, {
      id: row.id,
      startAt: actualStartAt,
      endAt: actualEndAt,
      allDay: actualAllDay,
      status: row.status ?? task.status ?? null,
      sourceKind: row.sourceKind ?? null,
      originalStartAt: serializeDbTimestamp(originalStartAt),
    });
  }

  for (const task of taskRows) {
    const rule = recurrenceByTask.get(task.id);
    if (!rule) continue;

    const baseStart = task.startAt ?? task.endAt;
    if (!baseStart) continue;
    const baseEnd =
      task.startAt && task.endAt ? task.endAt : (task.endAt ?? task.startAt);
    const baseStartLocal = dbTimestampToLocalDate(baseStart);
    const baseEndLocal = dbTimestampToLocalDate(baseEnd);
    if (!baseStartLocal) continue;
    const segments = segmentsByTask.get(task.id) ?? [];
    const segmentEnvelopeMs = getRecurrenceSegmentEnvelopeMs(segments);
    const generationRangeStart = new Date(
      rangeStart.getTime() - segmentEnvelopeMs,
    );
    const generationRangeEnd = new Date(rangeEnd.getTime() + segmentEnvelopeMs);
    const baseApplied = applyRecurrenceScheduleSegment({
      canonicalStart: baseStartLocal,
      canonicalEnd: baseEndLocal,
      baseAllDay: task.allDay ?? false,
      segments,
    });

    if (
      shouldIncludeTaskScheduleOccurrence({
        start: baseApplied.startAt,
        end: baseApplied.endAt,
        status: task.status,
        rangeStart,
        rangeEnd,
        blocked:
          hiddenOccurrences.has(occurrenceKey(task.id, baseStart)) ||
          explicitCanonicalOccurrences.has(occurrenceKey(task.id, baseStart)),
      })
    ) {
      const canonicalKey = occurrenceKey(task.id, baseStart);
      const key = canonicalKey;
      if (
        !hiddenOccurrences.has(canonicalKey) &&
        !explicitCanonicalOccurrences.has(canonicalKey)
      ) {
        setOccurrence(task.id, key, {
          id: null,
          startAt: baseApplied.startAt,
          endAt: baseApplied.endAt,
          allDay: baseApplied.allDay,
          status: task.status ?? null,
          sourceKind: "task_schedule",
          originalStartAt: serializeDbTimestamp(baseApplied.originalStartAt),
        });
      }
    }

    const parsed = parseRrule(rule.rrule);
    const config = {
      freq: parsed.freq,
      interval: parsed.interval,
      byDay: parsed.byDay,
      skipWeekend: rule.skipWeekend,
      skipHoliday: rule.skipHoliday,
      skipMode: rule.skipMode,
      endCount: rule.recurForever ? null : rule.endCount,
      endDate: rule.recurForever
        ? null
        : rule.endDate
          ? serializeDbTimestamp(rule.endDate)
          : null,
    };
    const durationMs = task.endAt
      ? getOccurrenceDurationMs(baseStart, baseEnd)
      : null;
    const occurrenceRangeStart =
      durationMs !== null && durationMs > 0
        ? new Date(generationRangeStart.getTime() - durationMs)
        : generationRangeStart;
    const count = estimateOccurrenceCount(
      baseStartLocal,
      generationRangeEnd,
      config,
    );
    const upcomingOccurrences = computeOccurrenceCandidatesInRange(
      baseStartLocal,
      config,
      occurrenceRangeStart,
      generationRangeEnd,
      count,
    );

    for (const {
      canonicalStart: nextStart,
      occurrenceStart: shiftedStart,
    } of upcomingOccurrences) {
      const canonicalEnd = applyOccurrenceDuration(nextStart, durationMs);
      const shiftedEnd = applyOccurrenceDuration(shiftedStart, durationMs);
      const applied = applyRecurrenceScheduleSegment({
        canonicalStart: nextStart,
        canonicalEnd,
        baseStartAt: shiftedStart,
        baseEndAt: shiftedEnd,
        baseAllDay: task.allDay ?? false,
        segments,
      });
      if (
        !occurrenceOverlapsRange(
          applied.startAt,
          applied.endAt,
          rangeStart,
          rangeEnd,
        )
      )
        continue;

      const canonicalStartDb =
        localDateToDbTimestampDate(nextStart) ?? nextStart;
      const actualStartDb =
        localDateToDbTimestampDate(applied.startAt) ?? applied.startAt;
      const actualEndDb = applied.endAt
        ? (localDateToDbTimestampDate(applied.endAt) ?? applied.endAt)
        : null;
      const canonicalKey = occurrenceKey(task.id, canonicalStartDb);
      const key = canonicalKey;
      if (
        hiddenOccurrences.has(canonicalKey) ||
        explicitCanonicalOccurrences.has(canonicalKey)
      )
        continue;

      setOccurrence(task.id, key, {
        id: null,
        startAt: actualStartDb,
        endAt: actualEndDb,
        allDay: applied.allDay,
        status: normalizeTaskStatus(rule.resetStatusTo || "open") || "open",
        sourceKind: "rrule",
        originalStartAt: serializeDbTimestamp(canonicalStartDb),
      });
    }
  }

  const effectiveByTask = new Map<string, EffectiveOccurrence>();
  for (const [taskId, occurrences] of occurrenceMaps) {
    const effective = chooseEarliestOpenOccurrence([...occurrences.values()], {
      getStart: (occurrence) => dbTimestampToLocalDate(occurrence.startAt),
      getStatus: (occurrence) => occurrence.status,
    });
    if (effective) effectiveByTask.set(taskId, effective);
  }

  return effectiveByTask;
}

async function listTasks(request: NextRequest) {
  const user = await getSession();
  if (!user) {
    return NextResponse.json({ detail: "認証が必要です" }, { status: 401 });
  }

  const { searchParams } = new URL(request.url);
  const todaySummaryOnly = searchParams.get("today_summary") === "true";
  let readableProjectIds: string[];
  try {
    readableProjectIds = (await resolveReadScope(user, searchParams)).projectIds;
  } catch (error) {
    if (error instanceof TaskBrowseScopeError) {
      return NextResponse.json(
        { detail: error.message },
        { status: error.status },
      );
    }
    throw error;
  }
  if (readableProjectIds.length === 0) {
    return jsonWithConditional(request, []);
  }

  const taskRows = await db
    .select()
    .from(tasks)
    .where(
      and(
        inArray(tasks.projectId, readableProjectIds),
        isNull(tasks.deletedAt),
        todaySummaryOnly ? todayTaskListCondition() : undefined,
      ),
    )
    .orderBy(
      sql`${tasks.sortOrder} asc nulls last`,
      tasks.projectId,
      sql`${tasks.parentTaskId} asc nulls first`,
      tasks.createdAt,
      tasks.id,
    );

  if (taskRows.length === 0) {
    return jsonWithConditional(request, []);
  }

  const taskIds = taskRows.map((t) => t.id);
  const projectIds = [...new Set(taskRows.map((t) => t.projectId))];

  const projectRowsQuery = db
    .select({
      id: projects.id,
      name: projects.name,
      projectMetadata: projects.projectMetadata,
      isCompleted: projects.isCompleted,
    })
    .from(projects)
    .where(and(inArray(projects.id, projectIds), isNull(projects.deletedAt)));

  const assigneeRowsQuery = db
    .select({
      id: taskAssignees.id,
      taskId: taskAssignees.taskId,
      userId: taskAssignees.userId,
      isPrimary: taskAssignees.isPrimary,
      assignedAt: taskAssignees.assignedAt,
      displayName: users.displayName,
      username: users.username,
    })
    .from(taskAssignees)
    .leftJoin(users, eq(taskAssignees.userId, users.id))
    .where(inArray(taskAssignees.taskId, taskIds));

  // tags
  const tagRowsQuery = db
    .select({
      taskId: taskTags.taskId,
      id: tags.id,
      spaceId: tags.spaceId,
      name: tags.name,
      color: tags.color,
      createdBy: tags.createdBy,
      createdAt: tags.createdAt,
    })
    .from(taskTags)
    .innerJoin(tags, eq(taskTags.tagId, tags.id))
    .where(inArray(taskTags.taskId, taskIds));

  // active time entries
  const activeEntriesQuery = db
    .select()
    .from(timeEntries)
    .where(currentUserLiveTimerCondition(taskIds, user.id));

  // 完了済み time entries の合計（タスクごと）
  const totalTimeRowsQuery = db
    .select({
      taskId: timeEntries.taskId,
      totalSeconds: timerDurationSecondsSql(
        timeEntries.startedAt,
        timeEntries.endedAt,
      ),
    })
    .from(timeEntries)
    .where(
      and(
        inArray(timeEntries.taskId, taskIds),
        isNull(timeEntries.deletedAt),
        isNotNull(timeEntries.endedAt),
      ),
    )
    .groupBy(timeEntries.taskId);

  // 繰り返し設定を持つタスクID
  const recurrenceRowsQuery = db
    .select()
    .from(taskRecurrenceRules)
    .where(inArray(taskRecurrenceRules.taskId, taskIds));
  const [
    projectRows,
    assigneeRows,
    tagRows,
    activeEntries,
    totalTimeRows,
    recurrenceRows,
  ] = await Promise.all([
    projectRowsQuery,
    assigneeRowsQuery,
    tagRowsQuery,
    activeEntriesQuery,
    totalTimeRowsQuery,
    recurrenceRowsQuery,
  ]);
  const recurrenceTaskIds = new Set(recurrenceRows.map((r) => r.taskId));
  const effectiveOccurrences = await resolveTaskListEffectiveOccurrences(
    taskRows,
    recurrenceRows,
  );

  const assigneesByTask = new Map<string, unknown[]>();
  for (const a of assigneeRows) {
    const list = assigneesByTask.get(a.taskId) || [];
    list.push({
      id: a.id,
      task_id: a.taskId,
      user_id: a.userId,
      is_primary: a.isPrimary,
      assigned_at: a.assignedAt,
      display_name: a.displayName,
      username: a.username,
    });
    assigneesByTask.set(a.taskId, list);
  }

  const tagsByTask = new Map<string, unknown[]>();
  for (const t of tagRows) {
    const list = tagsByTask.get(t.taskId) || [];
    list.push({
      id: t.id,
      space_id: t.spaceId,
      name: t.name,
      color: t.color,
      created_by: t.createdBy,
      created_at: t.createdAt,
    });
    tagsByTask.set(t.taskId, list);
  }

  const activeByTask = new Map<string, unknown>();
  for (const e of activeEntries) {
    activeByTask.set(e.taskId, {
      id: e.id,
      task_id: e.taskId,
      user_id: e.userId,
      started_at: serializeTimerTimestamp(e.startedAt),
      ended_at: serializeTimerTimestamp(e.endedAt),
      duration_seconds:
        e.startedAt && e.endedAt
          ? calculateTimerDurationSeconds(e.startedAt, e.endedAt)
          : null,
      source: e.source,
      note: e.note,
    });
  }

  const totalTimeByTask = new Map<string, number>();
  for (const r of totalTimeRows) {
    totalTimeByTask.set(r.taskId, r.totalSeconds);
  }

  const projectColorById = new Map<string, string | null>();
  const projectNameById = new Map<string, string | null>();
  const projectCompletedById = new Map<string, boolean>();
  for (const project of projectRows) {
    projectNameById.set(project.id, project.name);
    projectCompletedById.set(project.id, project.isCompleted);
    projectColorById.set(
      project.id,
      extractProjectColor(project.projectMetadata),
    );
  }

  const result = taskRows.map((t) => {
    const base = serializeAutoCloseOnDue(
      t,
      taskToSnake(t as unknown as Record<string, unknown>),
    );
    base.assignees = assigneesByTask.get(t.id) || [];
    base.tags = tagsByTask.get(t.id) || [];
    base.active_time_entry = activeByTask.get(t.id) || null;
    base.total_time_seconds = totalTimeByTask.get(t.id) || 0;
    base.has_recurrence = recurrenceTaskIds.has(t.id);
    const effectiveOccurrence = effectiveOccurrences.get(t.id);
    if (effectiveOccurrence) {
      base.effective_start_at = serializeTaskListTimestamp(
        effectiveOccurrence.startAt,
        effectiveOccurrence.allDay,
      );
      base.effective_end_at = serializeTaskListTimestamp(
        effectiveOccurrence.endAt,
        effectiveOccurrence.allDay,
      );
      base.effective_all_day = effectiveOccurrence.allDay;
      base.effective_occurrence_id = effectiveOccurrence.id;
      base.effective_occurrence_start_at = serializeTaskListTimestamp(
        effectiveOccurrence.startAt,
        effectiveOccurrence.allDay,
      );
      base.effective_occurrence_end_at = serializeTaskListTimestamp(
        effectiveOccurrence.endAt,
        effectiveOccurrence.allDay,
      );
      base.effective_occurrence_original_start_at =
        effectiveOccurrence.originalStartAt;
      base.effective_occurrence_source_kind = effectiveOccurrence.sourceKind;
      base.effective_occurrence_status = effectiveOccurrence.status;
    }
    base.project_name = projectNameById.get(t.projectId) || null;
    base.project_color = projectColorById.get(t.projectId) || null;
    base.project_is_completed = projectCompletedById.get(t.projectId) ?? false;
    return base;
  });

  return jsonWithConditional(request, result);
}

async function createTask(request: NextRequest) {
  const user = await getSession();
  if (!user) {
    return NextResponse.json({ detail: "認証が必要です" }, { status: 401 });
  }

  const body = await request.json();
  const {
    project_id,
    knowledge_node_id,
    title,
    description,
    status,
    priority,
    start_at,
    end_at,
    all_day,
    reminder_offsets,
    notifications_enabled,
    tag_ids,
    assignee_ids,
    parent_task_id,
    estimated_hours,
    metadata,
    auto_close_on_due,
  } = body;
  const normalizedStatus = normalizeTaskStatus(status || "todo");

  const normalizedTitle = normalizeTaskTitle(title);
  if (!project_id || !normalizedTitle) {
    return NextResponse.json(
      { detail: "project_idとtitleは必須です" },
      { status: 400 },
    );
  }

  const [canWrite, canRead] = await Promise.all([
    canWriteProjectId(user, project_id),
    canReadProjectId(user, project_id),
  ]);
  if (!canWrite || !canRead) {
    return NextResponse.json({ detail: "権限がありません" }, { status: 403 });
  }

  const normalizedKnowledgeNodeId = normalizeOptionalUuid(knowledge_node_id);
  if (normalizedKnowledgeNodeId) {
    try {
      await assertTaskDocsNodeLinkAllowed(
        normalizedKnowledgeNodeId,
        String(project_id),
        user,
      );
    } catch (error) {
      if (error instanceof TaskDocsNodeInvariantError) {
        return NextResponse.json({ detail: error.message }, { status: error.status });
      }
      throw error;
    }
  }

  const { tagIds: normalizedTagIds, invalidTagIds } =
    await resolveProjectTagIds(project_id, tag_ids);
  if (invalidTagIds.length > 0) {
    return NextResponse.json(
      { detail: "タスクのスペース外タグは指定できません" },
      { status: 400 },
    );
  }

  const normalizedAssigneeIds =
    Array.isArray(assignee_ids) && assignee_ids.length > 0
      ? [...new Set(assignee_ids)]
      : [user.id];
  const normalizedParentTaskId = normalizeOptionalUuid(parent_task_id);

  try {
    // トップレベルの新規タスクは ALL 表示の先頭に置く。
    // サブタスクは親配下だけの順序なので、従来通り同じ親の先頭に置く。
    // Operational ordering is scoped to projects the actor participates in.
    // A global admin may still create a task via direct project permission,
    // but must not perturb the cross-project "ALL" ordering for projects they
    // have not joined.
    const readableSortProjectIds = normalizedParentTaskId
      ? []
      : await getParticipatingProjectIds(user.id);
    const sortProjectIds =
      !normalizedParentTaskId && readableSortProjectIds.includes(project_id)
        ? readableSortProjectIds
        : [project_id];
    const sortScope = normalizedParentTaskId
      ? and(
          eq(tasks.projectId, project_id),
          eq(tasks.parentTaskId, normalizedParentTaskId),
          isNull(tasks.deletedAt),
        )
      : and(
          inArray(tasks.projectId, sortProjectIds),
          isNull(tasks.parentTaskId),
          isNull(tasks.deletedAt),
        );
    const [minRow] = await db
      .select({ minSort: min(tasks.sortOrder) })
      .from(tasks)
      .where(sortScope);
    const newSortOrder = (minRow?.minSort ?? 0) - 1;

    const inferredAllDay =
      all_day ?? (isDateOnlyTaskInput(start_at) || isDateOnlyTaskInput(end_at));
    const parsedStartAt = parseTaskWallClockDate(start_at);
    const parsedEndAt = parseTaskWallClockDate(end_at);
    const defaultNotificationsEnabled = getTaskNotificationsDefaultEnabled(
      (user.userSettings as Record<string, unknown> | null) ?? {},
    );
    let taskMetadata: Record<string, unknown>;
    try {
      taskMetadata = normalizeTaskAgentMetadata(stripGoogleCalendarMetadata(metadata));
    } catch {
      return NextResponse.json({ detail: "エージェント担当の入力を確認してください" }, { status: 400 });
    }
    if (!("agent_triage_status" in taskMetadata)) {
      taskMetadata.agent_triage_status = "pending";
    }

    const taskInsertValues = {
      projectId: project_id,
      knowledgeNodeId: normalizedKnowledgeNodeId,
      title: normalizedTitle,
      description: description || null,
      status: normalizedStatus,
      priority: priority || "medium",
      startAt: parsedStartAt ? toDbLocalTimestamp(parsedStartAt) : null,
      endAt: parsedEndAt ? toDbLocalTimestamp(parsedEndAt) : null,
      allDay: inferredAllDay,
      reminderOffsets: Array.isArray(reminder_offsets)
        ? reminder_offsets
        : null,
      notificationsEnabled:
        notifications_enabled === undefined
          ? defaultNotificationsEnabled
          : !!notifications_enabled,
      createdBy: user.id,
      taskMetadata,
      estimatedHours: estimated_hours != null ? Number(estimated_hours) : null,
      sortOrder: newSortOrder,
      parentTaskId: normalizedParentTaskId,
      completedAt:
        normalizedStatus === "closed" ? toDbLocalTimestamp(new Date()) : null,
      autoCloseOnDue:
        auto_close_on_due === undefined ? false : Boolean(auto_close_on_due),
    };
    const buildResponse = async (tx: Parameters<Parameters<typeof db.transaction>[0]>[0], task: typeof tasks.$inferSelect) => {
      const result = serializeAutoCloseOnDue(
        task,
        taskToSnake(task as unknown as Record<string, unknown>),
      );
      result.assignees = normalizedAssigneeIds.map(
        (userId: string, i: number) => ({
          id: crypto.randomUUID(),
          task_id: task.id,
          user_id: userId,
          is_primary: i === 0,
          display_name: userId === user.id ? user.displayName : null,
          username: userId === user.id ? user.username : null,
        }),
      );
      if (normalizedTagIds.length > 0) {
        const insertedTags = await tx
          .select({
            id: tags.id,
            spaceId: tags.spaceId,
            name: tags.name,
            color: tags.color,
            createdBy: tags.createdBy,
            createdAt: tags.createdAt,
          })
          .from(taskTags)
          .innerJoin(tags, eq(taskTags.tagId, tags.id))
          .where(eq(taskTags.taskId, task.id));
        result.tags = insertedTags.map((tag) => ({
          id: tag.id,
          space_id: tag.spaceId,
          name: tag.name,
          color: tag.color,
          created_by: tag.createdBy,
          created_at: tag.createdAt,
        }));
      } else {
        result.tags = [];
      }
      result.active_time_entry = null;
      return { task, result };
    };
    const { task, result } = normalizedParentTaskId
      ? await db.transaction(async (tx) => {
          // Parent creation and project moves share sorted project advisory
          // locks. Revalidate the parent row while it is locked, then insert
          // the child before releasing the transaction lock.
          await lockTaskProjectIds(tx, [project_id]);
          await assertTaskProjectAccessInTransaction(tx, [project_id], user, {
            requireRead: true,
          });
          if (normalizedKnowledgeNodeId) {
            await assertTaskDocsNodeLinkAllowedInTransaction(
              tx,
              normalizedKnowledgeNodeId,
              String(project_id),
              user,
            );
          }
          const [parent] = await tx
            .select({ id: tasks.id, projectId: tasks.projectId })
            .from(tasks)
            .where(
              and(
                eq(tasks.id, normalizedParentTaskId),
                isNull(tasks.deletedAt),
              ),
            )
            .for("update")
            .limit(1);
          if (!parent) {
            throw new TaskParentProjectInvariantError(
              404,
              "parent_task_id must reference an active task",
            );
          }
          if (String(parent.projectId) !== String(project_id)) {
            throw new TaskParentProjectInvariantError(
              400,
              "parent_task_id must belong to the same project",
            );
          }
          const [inserted] = await tx
            .insert(tasks)
            .values(taskInsertValues)
            .returning();
          if (normalizedTagIds.length > 0) {
            await tx.insert(taskTags).values(
              normalizedTagIds.map((tagId: string) => ({
                taskId: inserted.id,
                tagId,
              })),
            );
          }
           if (normalizedAssigneeIds.length > 0) {
             await tx.insert(taskAssignees).values(
              normalizedAssigneeIds.map((userId: string, i: number) => ({
                taskId: inserted.id,
                userId,
                isPrimary: i === 0,
               })),
             );
           }
           const activity = await recordTaskActivity(tx, {
             taskId: inserted.id,
             userId: user.id,
             activityType: "task_created",
             payload: {
               project_id: String(project_id),
               status: normalizedStatus,
             },
           });
           if (normalizedStatus === "closed") {
             await enqueueKnowledgeCaptureForCompletion(tx, {
               taskId: inserted.id,
               projectId: project_id,
               status: normalizedStatus,
               completedAt: inserted.completedAt,
               activity,
               triggerUserId: user.id,
             });
           }
           return buildResponse(tx, inserted);
        })
      : await db.transaction(async (tx) => {
          await lockTaskProjectIds(tx, [project_id]);
          await assertTaskProjectAccessInTransaction(tx, [project_id], user, {
            requireRead: true,
          });
          if (normalizedKnowledgeNodeId) {
            await assertTaskDocsNodeLinkAllowedInTransaction(
              tx,
              normalizedKnowledgeNodeId,
              String(project_id),
              user,
            );
          }
          const [inserted] = await tx.insert(tasks).values(taskInsertValues).returning();
          if (normalizedTagIds.length > 0) {
            await tx.insert(taskTags).values(
              normalizedTagIds.map((tagId: string) => ({
                taskId: inserted.id,
                tagId,
              })),
            );
          }
           if (normalizedAssigneeIds.length > 0) {
             await tx.insert(taskAssignees).values(
              normalizedAssigneeIds.map((userId: string, i: number) => ({
                taskId: inserted.id,
                userId,
                isPrimary: i === 0,
               })),
             );
           }
           const activity = await recordTaskActivity(tx, {
             taskId: inserted.id,
             userId: user.id,
             activityType: "task_created",
             payload: {
               project_id: String(project_id),
               status: normalizedStatus,
             },
           });
           if (normalizedStatus === "closed") {
             await enqueueKnowledgeCaptureForCompletion(tx, {
               taskId: inserted.id,
               projectId: project_id,
               status: normalizedStatus,
               completedAt: inserted.completedAt,
               activity,
               triggerUserId: user.id,
             });
           }
           return buildResponse(tx, inserted);
        });

    enqueueAutoSyncGoogleCalendarForTask(task.id, user);
    return NextResponse.json(result);
  } catch (err) {
    if (err instanceof TaskParentProjectInvariantError) {
      return NextResponse.json({ detail: err.message }, { status: err.status });
    }
    if (err instanceof TaskDocsNodeInvariantError) {
      return NextResponse.json({ detail: err.message }, { status: err.status });
    }
    if (err instanceof TaskProjectAccessInvariantError) {
      return NextResponse.json({ detail: err.message }, { status: err.status });
    }
    console.error("Task creation error:", err);
    return NextResponse.json({ detail: String(err) }, { status: 500 });
  }
}

export async function GET(request: NextRequest) {
  return measureTaskApi("list", () => listTasks(request));
}

export async function POST(request: NextRequest) {
  return measureTaskApi("create", () => createTask(request));
}
