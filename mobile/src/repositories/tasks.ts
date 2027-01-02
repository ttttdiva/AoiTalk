import { mergeTaskAgentMetadataPatch } from "../lib/task-agent-assignees";
/**
 * Task Repository.
 *
 * M1 policy:
 *   - Reads (`list`, `get`): local-first. Return SQLite cache immediately,
 *     kick off a remote refresh when an AoiTalk network path exists. On cold
 *     cache + server path, wait
 *     for the remote call so the UI isn't empty.
 *   - Writes (`create`, `update`, `delete`): at M1 writes still go straight
 *     to the server when a server path exists; local cache is updated on
 *     success. If
 *     offline, the write is rejected with an `OfflineWriteError` (caller
 *     shows a toast). M2 replaces this with outbox-backed optimistic writes.
 *
 * Return shape matches `types/api.Task` so existing UI doesn't change.
 */

import { eq, isNull, isNotNull, and, desc } from "drizzle-orm";
import { getDb, schema } from "../db/client";
import { runForegroundSqliteWrite } from "../db/sqlite-write-coordinator";
import {
  assertActiveWriter,
  type SqliteHandle,
  type SqliteWriter,
} from "../db/sqlite-writer";
import { getToken, getTokenAuthScope } from "../lib/auth";
import {
  getConfiguredApiServerFingerprint,
  isApiConnectionError,
  isApiHttpError,
  isApiTimeoutError,
  probeApiReachability,
} from "../lib/api-client";
import {
  taskApi,
  TaskCompletionCancelledError,
} from "../lib/task-api";
import { normalizeTaskStatus } from "../lib/task-status";
import { isParticipatingProject } from "../lib/project-list-visibility";
import { nowServerNaiveIso } from "../lib/task-datetime";
import { rescheduleLocalTaskNotificationsFromCache } from "../lib/local-notifications";
import { canAttemptAoiTalkServer } from "../stores/network";
import type {
  Task as ApiTask,
  TaskAssignee,
  TaskAttachment,
  Tag,
} from "../types/api";
import { enqueueOutbox, getOutboxMutationWakeScope, randomId } from "./outbox";
import { notifyMutationQueued } from "../sync/task-mutation-wake";

type DbTask = typeof schema.tasks.$inferSelect;
const CACHED_TAGS_KEY = "mobile_cached_tags";
const TASK_TOMBSTONE_LEDGER_PREFIX = "tasks:tombstones:";
// The mobile SQLite schema is migrated by the mobile-db owner. Keep a small
// metadata mirror while older installs are still on the pre-field schema so
// sync never silently turns an enabled setting back off.
const AUTO_CLOSE_ON_DUE_METADATA_KEY = "mobile_auto_close_on_due";

type DbTaskWithAutoClose = DbTask & {
  autoCloseOnDue?: boolean | null;
};
type ApiTaskTag = NonNullable<ApiTask["tags"]>[number];

function safeTaskTagName(tag: ApiTaskTag): ApiTaskTag {
  const name = tag.name.trim();
  return { ...tag, name: name === tag.id ? "" : tag.name };
}

function normalizeTaskTagList(value: unknown): ApiTaskTag[] {
  if (!Array.isArray(value)) return [];
  return value
    .filter(
      (tag): tag is ApiTaskTag =>
        Boolean(
          tag &&
            typeof tag === "object" &&
            typeof (tag as Record<string, unknown>).id === "string" &&
            typeof (tag as Record<string, unknown>).name === "string",
        ),
    )
    .map(safeTaskTagName);
}

type TaskTombstoneLedgerContext = {
  storageKey: string;
  entries: Map<string, string>;
};

// `tasks.deleted_at` rows are normally retained locally, but a tombstone can
// arrive before the corresponding row (for example after an account switch
// or a partial cache repair).  Keep a small durable ledger in the existing
// sync_state cursor column so a later stale active payload cannot recreate it.
// The ledger lives only in sync_state; write failures propagate so the caller's
// transaction rolls back together with the ledger.

function parseTimestamp(value: unknown): number | null {
  if (typeof value !== "string" || !value.trim()) return null;
  const raw = value.trim();
  const normalized = /(?:Z|[+-]\d{2}:?\d{2})$/i.test(raw)
    ? raw
    : `${raw}Z`;
  const parsed = Date.parse(normalized);
  return Number.isFinite(parsed) ? parsed : null;
}

/** Compare server timestamps without treating a naive UTC value as local time. */
export function compareTaskTimestamps(
  left: string | null | undefined,
  right: string | null | undefined,
): number {
  const leftMs = parseTimestamp(left);
  const rightMs = parseTimestamp(right);
  if (leftMs !== null && rightMs !== null) {
    return leftMs === rightMs ? 0 : leftMs < rightMs ? -1 : 1;
  }
  if (left == null && right == null) return 0;
  if (left == null) return -1;
  if (right == null) return 1;
  return left === right ? 0 : left < right ? -1 : 1;
}

/** Async preparation (token read) for the task InWriter functions. */
export async function prepareTaskTombstoneLedgerKey(): Promise<string> {
  let scope = "anonymous";
  try {
    const token = await getToken();
    if (token) {
      scope =
        typeof getTokenAuthScope === "function"
          ? getTokenAuthScope(token)
          : token;
    }
  } catch {
    // Keep the anonymous fallback for lightweight test doubles and an
    // unavailable secure store.  Production auth transitions clear sync_state.
  }
  return `${TASK_TOMBSTONE_LEDGER_PREFIX}${scope}`;
}

function mergeTaskLedgerTimestamp(
  entries: Map<string, string>,
  id: string,
  timestamp: string,
): boolean {
  const previous = entries.get(id);
  if (previous && compareTaskTimestamps(timestamp, previous) < 0) return false;
  if (previous === timestamp) return false;
  entries.set(id, timestamp);
  return true;
}

function loadTaskTombstoneLedgerInWriter(
  tx: SqliteHandle,
  storageKey: string,
): TaskTombstoneLedgerContext {
  // sync_state is the only ledger store. SELECT errors propagate; only a
  // corrupt cursor JSON is treated as an empty ledger.
  const entries = new Map<string, string>();
  const rows = tx
    .select({ cursor: schema.syncState.cursor })
    .from(schema.syncState)
    .where(eq(schema.syncState.tableName, storageKey))
    .all();
  const raw = rows[0]?.cursor;
  if (typeof raw === "string" && raw.trim()) {
    let parsed: unknown = null;
    try {
      parsed = JSON.parse(raw);
    } catch {
      parsed = null;
    }
    if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) {
      for (const [id, timestamp] of Object.entries(
        parsed as Record<string, unknown>,
      )) {
        if (typeof timestamp === "string") {
          mergeTaskLedgerTimestamp(entries, id, timestamp);
        }
      }
    }
  }
  return { storageKey, entries };
}

function persistTaskTombstoneLedgerInWriter(
  tx: SqliteHandle,
  context: TaskTombstoneLedgerContext,
): void {
  // Failures propagate so the surrounding transaction rolls back with it.
  const cursor = JSON.stringify(Object.fromEntries(context.entries));
  tx.insert(schema.syncState)
    .values({
      tableName: context.storageKey,
      lastPulledAt: null,
      lastPushedAt: null,
      cursor,
    })
    .onConflictDoUpdate({
      target: schema.syncState.tableName,
      set: { cursor },
    })
    .run();
}

function readLocalTaskRowInWriter(
  tx: SqliteHandle,
  taskId: string,
): DbTask | null {
  try {
    const rows = tx
      .select()
      .from(schema.tasks)
      .where(eq(schema.tasks.id, taskId))
      .all();
    return (rows[0] as DbTask | undefined) ?? null;
  } catch {
    // Keep compatibility with very small repository test doubles that only
    // implement insert/update paths.
    return null;
  }
}

function autoCloseColumn(): unknown {
  return (schema.tasks as unknown as { autoCloseOnDue?: unknown })
    .autoCloseOnDue;
}

function autoCloseOnDueFromRow(
  row: DbTaskWithAutoClose,
  metadata: Record<string, unknown>,
): boolean {
  if (typeof row.autoCloseOnDue === "boolean") return row.autoCloseOnDue;
  return metadata[AUTO_CLOSE_ON_DUE_METADATA_KEY] === true;
}

function metadataWithAutoClose(
  metadata: Record<string, unknown>,
  value: unknown,
): Record<string, unknown> {
  if (typeof value !== "boolean") return metadata;
  return { ...metadata, [AUTO_CLOSE_ON_DUE_METADATA_KEY]: value };
}

// ---------- フォーカス毎フル取得の throttle ----------
// デルタ同期（runSync）が鮮度を担保するため、一覧のフル取得は
// (a) ローカル空の初回 (b) 明示的な pull-to-refresh (c) 前回から60秒経過
// のいずれかに限定する。スコープ単位で最終フル取得時刻を保持する。
const FULL_FETCH_THROTTLE_MS = 60_000;
const lastFullFetchAt = new Map<string, number>();
const taskListRefreshesInFlight = new Map<string, Promise<void>>();
export type TaskListRefreshEvent = {
  authScope: string | null | undefined;
};
const taskListRefreshListeners = new Set<
  (event: TaskListRefreshEvent) => void
>();

/**
 * フル取得を実行すべきか判定する純粋関数。
 * - force（明示refresh）: 常に取得
 * - localEmpty（ローカル空の初回）: 常に取得
 * - lastAt 未設定（そのスコープ初回）: 取得
 * - それ以外: 前回から FULL_FETCH_THROTTLE_MS 経過していれば取得
 */
export function shouldRunFullFetch(
  lastAt: number | undefined,
  now: number,
  localEmpty: boolean,
  force: boolean,
): boolean {
  if (force) return true;
  if (localEmpty) return true;
  if (lastAt === undefined) return true;
  return now - lastAt >= FULL_FETCH_THROTTLE_MS;
}

/** テスト用: スコープ別の最終フル取得時刻をクリアする。 */
export function resetTaskFullFetchThrottle(): void {
  lastFullFetchAt.clear();
}

function notifyTaskListRefresh(authScope: string | null | undefined): void {
  for (const listener of taskListRefreshListeners) {
    try {
      listener({ authScope });
    } catch {
      // A screen subscriber must not turn a committed cache refresh into a
      // failed repository request.
    }
  }
}

type TaskListIdentity = {
  authScope: string | null | undefined;
  serverFingerprint: string;
};

async function readTaskListIdentity(): Promise<TaskListIdentity> {
  const token = await getToken();
  const resolvedAuthScope = authScopeForToken(token);
  const authScope = resolvedAuthScope ?? (token ? `legacy-token:${token}` : null);
  let serverFingerprint: string;
  try {
    serverFingerprint = await getConfiguredApiServerFingerprint();
  } catch (error) {
    // Lightweight repository doubles sometimes provide only getToken. The
    // production auth module always has getTokenAuthScope, so a real storage
    // or server-configuration failure remains fail-closed.
    if (typeof getTokenAuthScope === "function") throw error;
    serverFingerprint = "legacy-server-identity-unavailable";
  }
  return { authScope, serverFingerprint };
}

function sameTaskListIdentity(
  left: TaskListIdentity,
  right: TaskListIdentity,
): boolean {
  return left.authScope === right.authScope
    && left.serverFingerprint === right.serverFingerprint;
}

function taskListRefreshKey(
  scopeKey: string,
  identity: TaskListIdentity,
): string {
  return JSON.stringify([
    identity.authScope ?? null,
    identity.serverFingerprint,
    scopeKey,
  ]);
}

function scheduleBackgroundTaskListRefresh(
  key: string,
  identity: TaskListIdentity,
  localIsEmpty: boolean,
  force: boolean,
  refresh: () => Promise<unknown>,
): Promise<void> | null {
  const inFlight = taskListRefreshesInFlight.get(key);
  if (inFlight) return inFlight;
  if (!shouldRunFullFetch(
      lastFullFetchAt.get(key),
      Date.now(),
      localIsEmpty,
      force,
    )) return null;

  const flight = Promise.resolve()
    .then(async () => {
      if (!sameTaskListIdentity(await readTaskListIdentity(), identity)) {
        throw new TaskListScopeChangedError();
      }
      if (!(await canUseServer())) return;
      if (!sameTaskListIdentity(await readTaskListIdentity(), identity)) {
        throw new TaskListScopeChangedError();
      }
      if (
        !shouldRunFullFetch(
          lastFullFetchAt.get(key),
          Date.now(),
          localIsEmpty,
          force,
        )
      ) return;
      await refresh();
      if (!sameTaskListIdentity(await readTaskListIdentity(), identity)) {
        throw new TaskListScopeChangedError();
      }
      lastFullFetchAt.set(key, Date.now());
    })
    .finally(() => {
      taskListRefreshesInFlight.delete(key);
    });
  taskListRefreshesInFlight.set(key, flight);
  // Default list reads are intentionally local-first. The promise remains
  // available to an explicit refresh caller, while background failures are
  // observed here and cannot become unhandled rejections.
  void flight.catch(() => undefined);
  return flight;
}

function taskMetadataWithCachedTags(
  task: Record<string, unknown>,
  existingMetadata?: unknown,
): Record<string, unknown> {
  const responseMetadata =
    task.metadata &&
    typeof task.metadata === "object" &&
    !Array.isArray(task.metadata)
      ? (task.metadata as Record<string, unknown>)
      : null;
  const previousMetadata =
    existingMetadata &&
    typeof existingMetadata === "object" &&
    !Array.isArray(existingMetadata)
      ? (existingMetadata as Record<string, unknown>)
      : {};
  const metadata = responseMetadata ?? previousMetadata;
  const withAutoClose = metadataWithAutoClose(
    metadata,
    task.auto_close_on_due,
  );
  const hasAuthoritativeTags =
    task.tags_complete === true ||
    (task.tags_complete === undefined &&
      Object.prototype.hasOwnProperty.call(task, "tags") &&
      Array.isArray(task.tags));
  const cachedTags = hasAuthoritativeTags
    ? task.tags
    : cachedTaskTags(existingMetadata);
  return {
    ...withAutoClose,
    [CACHED_TAGS_KEY]: normalizeTaskTagList(cachedTags),
  };
}

function cachedTaskTags(metadata: unknown): ApiTask["tags"] {
  if (!metadata || typeof metadata !== "object" || Array.isArray(metadata)) {
    return [];
  }
  return normalizeTaskTagList(
    (metadata as Record<string, unknown>)[CACHED_TAGS_KEY],
  );
}

function extractProjectColor(projectMetadata: unknown): string | null {
  if (
    !projectMetadata ||
    typeof projectMetadata !== "object" ||
    Array.isArray(projectMetadata)
  ) {
    return null;
  }
  const color = (projectMetadata as Record<string, unknown>).color;
  return typeof color === "string" && color.trim() ? color : null;
}

export class OfflineWriteError extends Error {
  constructor(msg = "サーバーに接続していないため実行できません") {
    super(msg);
    this.name = "OfflineWriteError";
  }
}

async function canUseServer(): Promise<boolean> {
  return canAttemptAoiTalkServer() && Boolean(await getToken());
}

const TASK_MUTATION_PREFLIGHT_TIMEOUT_MS = 2_000;

/**
 * A mutation may use the server only after a short read-only health probe.
 *
 * This prevents a stale `serverReachable=true` state from sending a write into
 * an endpoint that is currently black-holed. The probe itself is outside the
 * SQLite foreground coordinator and performs no server mutation.
 *
 * Once the actual mutation has been sent, its existing timeout semantics stay
 * unchanged because a timed-out POST/PATCH/DELETE can have an ambiguous server
 * outcome and must not be blindly replayed.
 */
async function canUseServerForTaskMutation(hasToken: boolean): Promise<boolean> {
  if (!canAttemptAoiTalkServer() || !hasToken) return false;
  return probeApiReachability(TASK_MUTATION_PREFLIGHT_TIMEOUT_MS);
}

/**
 * Only a transport failure or a terminal 401 is safe to replay.  HTTP
 * validation/permission/conflict responses and client-side timeouts have an
 * observable (or ambiguous) server outcome and must not be disguised as an
 * offline queue.
 */
function shouldQueueTaskMutation(error: unknown): boolean {
  if (isApiTimeoutError(error)) return false;
  if (isApiHttpError(error)) return error.status === 401;
  return isApiConnectionError(error);
}

function objectPayload(value: unknown): Record<string, unknown> {
  return value && typeof value === "object" && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : {};
}

/**
 * Return the task metadata supplied by a caller while keeping the legacy
 * `metadata` input alias working.  The FastAPI task contract calls this field
 * `task_metadata`; `metadata` is the response/display name used by Mobile.
 * When both are present the canonical field wins so a stale compatibility
 * value cannot overwrite an explicit patch.
 */
function taskMetadataInput(data: Record<string, unknown>): unknown {
  if (
    Object.prototype.hasOwnProperty.call(data, "task_metadata") &&
    data.task_metadata !== undefined
  ) {
    return data.task_metadata;
  }
  return data.metadata;
}

/**
 * Translate a Mobile task mutation into the canonical FastAPI wire shape.
 * `metadata` must not be sent: Pydantic ignores that legacy key and the
 * user's metadata would otherwise be silently discarded on create/update.
 */
function canonicalTaskMutationPayload(
  data: Record<string, unknown>,
): Record<string, unknown> {
  const payload = { ...data };
  const hasTaskMetadata = Object.prototype.hasOwnProperty.call(
    data,
    "task_metadata",
  );
  const hasLegacyMetadata = Object.prototype.hasOwnProperty.call(
    data,
    "metadata",
  );
  if (hasTaskMetadata && data.task_metadata !== undefined) {
    payload.task_metadata = data.task_metadata;
  } else if (hasLegacyMetadata) {
    payload.task_metadata = data.metadata;
  } else if (hasTaskMetadata) {
    // Preserve an explicitly supplied undefined value for callers that use
    // field-presence to represent a no-op patch; JSON.stringify will omit it.
    payload.task_metadata = data.task_metadata;
  }
  delete payload.metadata;
  return payload;
}

function authScopeForToken(token: string | null): string | null | undefined {
  if (!token) return null;
  // A few lightweight repository tests mock only getToken.  Production auth
  // always exports getTokenAuthScope; falling back to enqueueOutbox's resolver
  // keeps those doubles compatible without weakening the real scope contract.
  return typeof getTokenAuthScope === "function"
    ? getTokenAuthScope(token)
    : undefined;
}

function authScopeOption(
  authScope: string | null | undefined,
): { authScope?: string | null } {
  return authScope === undefined ? {} : { authScope };
}

/** Keep offline create replay payload independent from local display metadata. */
function buildTaskCreatePayload(
  data: Record<string, unknown>,
): Record<string, unknown> {
  const tagIds = Array.isArray(data.tag_ids)
    ? data.tag_ids.filter((value): value is string => typeof value === "string")
    : [];
  const assigneeIds = Array.isArray(data.assignee_ids)
    ? data.assignee_ids.filter(
        (value): value is string => typeof value === "string",
      )
    : [];
  return {
    project_id: String(data.project_id ?? ""),
    title: String(data.title ?? ""),
    description: (data.description as string | null) ?? null,
    status: normalizeTaskStatus(data.status ?? "open"),
    // FastAPI defaults to medium (and accepts normal as a legacy alias), so
    // never enqueue the old UI-only fallback when priority is omitted.
    priority: String(data.priority ?? "medium"),
    start_at: (data.start_at as string | null) ?? null,
    end_at: (data.end_at as string | null) ?? null,
    all_day: Boolean(data.all_day),
    auto_close_on_due: data.auto_close_on_due === true,
    reminder_offsets: Array.isArray(data.reminder_offsets)
      ? data.reminder_offsets
      : [],
    notifications_enabled: data.notifications_enabled !== false,
    estimated_hours:
      typeof data.estimated_hours === "number" ? data.estimated_hours : null,
    parent_task_id: (data.parent_task_id as string | null) ?? null,
    tag_ids: tagIds,
    assignee_ids: assigneeIds,
    recurrence_rrule:
      typeof data.recurrence_rrule === "string"
        ? data.recurrence_rrule
        : null,
    recurrence_timezone:
      typeof data.recurrence_timezone === "string"
        ? data.recurrence_timezone
        : "Asia/Tokyo",
    task_metadata: objectPayload(taskMetadataInput(data)),
    sort_order:
      typeof data.sort_order === "number" ? data.sort_order : null,
    source: String(data.source ?? "mobile"),
  };
}

export function toApiShape(
  row: DbTask,
  projectName?: string | null,
  projectColor?: string | null,
): ApiTask {
  const metadata = (row.taskMetadata as Record<string, unknown> | null) ?? {};
  const autoCloseOnDue = autoCloseOnDueFromRow(
    row as DbTaskWithAutoClose,
    metadata,
  );
  return {
    id: row.id,
    project_id: row.projectId,
    project_name: projectName ?? null,
    project_color: projectColor ?? null,
    title: row.title,
    description: row.description ?? null,
    status: normalizeTaskStatus(row.status),
    priority: row.priority ?? "medium",
    start_at: row.startAt ?? null,
    end_at: row.endAt ?? null,
    all_day: Boolean(row.allDay),
    auto_close_on_due: autoCloseOnDue,
    notifications_enabled: row.notificationsEnabled ?? true,
    source: row.source ?? "local",
    created_by: row.createdBy ?? null,
    completed_at: row.completedAt ?? null,
    archived_at: row.archivedAt ?? null,
    estimated_hours: row.estimatedHours ?? null,
    parent_task_id: row.parentTaskId ?? null,
    created_at: row.createdAt ?? "",
    updated_at: row.updatedAt ?? "",
    deleted_at: row.deletedAt ?? null,
    metadata,
    assignees: [],
    // SQLite task rows intentionally do not duplicate the assignee aggregate.
    // A detail snapshot can fill it later, but an empty local array alone must
    // never be treated as an explicit server-side clear.
    assignees_complete: false,
    recurrence_rule: null,
    tags: cachedTaskTags(metadata),
    tags_complete: false,
    sort_order: row.sortOrder ?? undefined,
  } as unknown as ApiTask;
}

/**
 * Upsert remote tasks inside an active write unit. Returns true when the
 * caller should reschedule local task notifications after the commit.
 */
export function applyRemoteTasksInWriter(
  writer: SqliteWriter,
  tx: SqliteHandle,
  list: ApiTask[],
  ledgerKey: string,
): boolean {
  assertActiveWriter(writer);
  if (!list.length) return false;
  const now = nowServerNaiveIso();
  // Some push acknowledgements and rolling API versions include deleted_at in
  // the change payload itself.  Handle those as tombstones first; otherwise a
  // subsequent active upsert would clear the deletion marker.
  const tombstones: Array<{ id: string; deleted_at?: string | null }> = [];
  const activeTasks: ApiTask[] = [];
  for (const task of list) {
    const deletedAt = (task as unknown as Record<string, unknown>).deleted_at;
    if (typeof deletedAt === "string" && deletedAt.trim()) {
      tombstones.push({ id: task.id, deleted_at: deletedAt });
    } else {
      activeTasks.push(task);
    }
  }
  const tombstoneReschedule = tombstones.length
    ? applyTaskTombstonesInWriter(writer, tx, tombstones, ledgerKey)
    : false;
  if (!activeTasks.length) return tombstoneReschedule;

  const ledger = loadTaskTombstoneLedgerInWriter(tx, ledgerKey);
  let ledgerChanged = false;
  for (const t of activeTasks) {
    const anyT = t as unknown as Record<string, unknown>;
    const existing = readLocalTaskRowInWriter(tx, t.id);
    const hasIncomingVersion =
      typeof anyT.updated_at === "string" && anyT.updated_at.trim().length > 0;
    const incomingUpdatedAt: string =
      hasIncomingVersion
        ? String(anyT.updated_at)
        : now;
    const hasExplicitActiveMarker =
      Object.prototype.hasOwnProperty.call(anyT, "deleted_at") &&
      anyT.deleted_at == null;
    const knownTombstoneAt =
      ledger.entries.get(t.id) ?? existing?.deletedAt ?? null;
    const isCrossDeviceRestore =
      hasExplicitActiveMarker &&
      hasIncomingVersion &&
      knownTombstoneAt != null &&
      compareTaskTimestamps(incomingUpdatedAt, knownTombstoneAt) > 0;
    // A local tombstone is terminal until an explicit restore operation.  In
    // particular, stale active payloads from a full-list refresh must never
    // resurrect a deleted row. A canonical server row with an explicit null
    // deleted_at and a newer updated_at is the cross-device restore signal.
    if (
      (existing?.deletedAt != null || ledger.entries.has(t.id)) &&
      !isCrossDeviceRestore
    ) {
      continue;
    }
    if (isCrossDeviceRestore && ledger.entries.delete(t.id)) {
      ledgerChanged = true;
    }
    if (
      existing?.updatedAt &&
      compareTaskTimestamps(incomingUpdatedAt, existing.updatedAt) <= 0
    ) {
      // Last-write-wins for active rows.  Equality is intentionally ignored:
      // the local value is already at least as fresh as this payload.
      continue;
    }
    const taskMetadata = taskMetadataWithCachedTags(anyT, existing?.taskMetadata);
    const insertValues: Record<string, unknown> = {
      id: t.id,
      projectId: (anyT.project_id as string) ?? "",
      title: t.title,
      description: (anyT.description as string | null) ?? null,
      status: normalizeTaskStatus(t.status),
      priority: (anyT.priority as string | null) ?? null,
      startAt: (anyT.start_at as string | null) ?? null,
      endAt: (anyT.end_at as string | null) ?? null,
      allDay: Boolean(anyT.all_day),
      reminderOffsets: (anyT.reminder_offsets as unknown) ?? null,
      notificationsEnabled:
        (anyT.notifications_enabled as boolean | null) ?? true,
      source: (anyT.source as string | null) ?? null,
      createdBy: (anyT.created_by as string | null) ?? null,
      completedAt: (anyT.completed_at as string | null) ?? null,
      archivedAt: (anyT.archived_at as string | null) ?? null,
      estimatedHours: (anyT.estimated_hours as number | null) ?? null,
      parentTaskId: (anyT.parent_task_id as string | null) ?? null,
      taskMetadata,
      sortOrder: (anyT.sort_order as number | null) ?? null,
      createdAt: (anyT.created_at as string | null) ?? now,
      updatedAt: (anyT.updated_at as string | null) ?? now,
      deletedAt: null,
    };
    const autoClose = anyT.auto_close_on_due;
    if (autoCloseColumn() && typeof autoClose === "boolean") {
      insertValues.autoCloseOnDue = autoClose;
    }
    const conflictSet: Record<string, unknown> = {
      projectId: (anyT.project_id as string) ?? "",
      title: t.title,
      description: (anyT.description as string | null) ?? null,
      status: normalizeTaskStatus(t.status),
      priority: (anyT.priority as string | null) ?? null,
      startAt: (anyT.start_at as string | null) ?? null,
      endAt: (anyT.end_at as string | null) ?? null,
      allDay: Boolean(anyT.all_day),
      reminderOffsets: (anyT.reminder_offsets as unknown) ?? null,
      notificationsEnabled:
        (anyT.notifications_enabled as boolean | null) ?? true,
      completedAt: (anyT.completed_at as string | null) ?? null,
      archivedAt: (anyT.archived_at as string | null) ?? null,
      estimatedHours: (anyT.estimated_hours as number | null) ?? null,
      parentTaskId: (anyT.parent_task_id as string | null) ?? null,
      taskMetadata,
      sortOrder: (anyT.sort_order as number | null) ?? null,
      // createdAt もサーバー値で上書きする。端末生成時の暫定値を残すと、
      // 表記の違いで一覧の並び順がローカル読み出しとサーバー応答でずれる。
      createdAt: (anyT.created_at as string | null) ?? now,
      updatedAt: (anyT.updated_at as string | null) ?? now,
      deletedAt: null,
    };
    if (autoCloseColumn() && typeof autoClose === "boolean") {
      conflictSet.autoCloseOnDue = autoClose;
    }
    tx
      .insert(schema.tasks)
      .values(insertValues as never)
      .onConflictDoUpdate({
        target: schema.tasks.id,
        set: conflictSet as never,
      })
      .run();
  }
  if (ledgerChanged) persistTaskTombstoneLedgerInWriter(tx, ledger);
  return true;
}

export async function applyRemoteTasks(list: ApiTask[]): Promise<void> {
  if (!list.length) return;
  const ledgerKey = await prepareTaskTombstoneLedgerKey();
  const reschedule = await runForegroundSqliteWrite((writer) =>
    getDb().transaction((tx) =>
      applyRemoteTasksInWriter(writer, tx, list, ledgerKey),
    ),
  );
  if (reschedule) void rescheduleLocalTaskNotificationsFromCache();
}

/**
 * Compute task rows omitted from a canonical task list.
 *
 * The server list is already ACL-filtered.  Reconciliation is therefore
 * limited to the requested project/space scope and never treats unrelated
 * local-only tasks as revoked.
 */
export function missingRemoteTaskIds(
  existing: Array<{ id: string; projectId: string }>,
  canonical: ApiTask[],
  scope: { projectId?: string | null; projectIds?: Iterable<string> } = {},
): string[] {
  const visibleIds = new Set(canonical.map((task) => task.id));
  const scopedProjectIds = scope.projectIds
    ? new Set(scope.projectIds)
    : null;
  return existing
    .filter((task) => {
      if (scope.projectId) return task.projectId === scope.projectId;
      if (scopedProjectIds) return scopedProjectIds.has(task.projectId);
      return true;
    })
    .filter((task) => !visibleIds.has(task.id))
    .map((task) => task.id);
}

type TaskListScope = { projectId?: string | null; spaceId?: string | null };

class TaskListScopeChangedError extends Error {
  constructor() {
    super("認証状態が変更されたかサーバー設定が切り替わったためタスク一覧の適用を中止しました");
    this.name = "TaskListScopeChangedError";
  }
}

async function readCanonicalTaskRows(scope: TaskListScope) {
  const db = getDb();
  const base = db
    .select({
      id: schema.tasks.id,
      projectId: schema.tasks.projectId,
      updatedAt: schema.tasks.updatedAt,
      ownerId: schema.projects.ownerId,
      spaceId: schema.projects.spaceId,
    })
    .from(schema.tasks)
    .leftJoin(schema.projects, eq(schema.tasks.projectId, schema.projects.id));
  const rows = await base.where(
    and(
      isNull(schema.tasks.deletedAt),
      isNull(schema.tasks.archivedAt),
      ...(scope.projectId
        ? [eq(schema.tasks.projectId, scope.projectId)]
        : scope.spaceId
          ? [eq(schema.projects.spaceId, scope.spaceId)]
          : []),
    ),
  );
  // A full-scope refresh must not hide unsynced local-only projects.  The
  // explicit project/space refreshes are already constrained by their server
  // request and can reconcile every row in that scope.
  const existing = rows.filter(
    (row) => scope.projectId || scope.spaceId || row.ownerId != null,
  );
  return existing;
}

async function pendingTaskIds(authScope: string | null | undefined): Promise<Set<string>> {
  // Include failed/blocked operations too: they still own unsent user data.
  const rows = await getDb().select({
    entityId: schema.outbox.entityId,
    authScope: schema.outbox.authScope,
  }).from(schema.outbox).where(eq(schema.outbox.tableName, "tasks"));
  return new Set(rows.filter((row) => row.authScope == null || row.authScope === authScope)
    .map((row) => row.entityId));
}

async function captureTaskListSnapshot(
  scope: TaskListScope,
  expectedIdentity?: TaskListIdentity,
) {
  const identity = await readTaskListIdentity();
  if (expectedIdentity && !sameTaskListIdentity(identity, expectedIdentity)) {
    throw new TaskListScopeChangedError();
  }
  const pending = await pendingTaskIds(identity.authScope);
  const rows = await readCanonicalTaskRows(scope);
  return {
    ...identity,
    pending,
    rows: new Map(rows.map((row) => [row.id, row])),
  };
}

type TaskListSnapshot = Awaited<ReturnType<typeof captureTaskListSnapshot>>;

async function applyCanonicalTaskList(
  list: ApiTask[],
  scope: TaskListScope,
  snapshot: TaskListSnapshot,
): Promise<void> {
  await runForegroundSqliteWrite(async (writer) => {
    if (!sameTaskListIdentity(await readTaskListIdentity(), snapshot)) {
      throw new TaskListScopeChangedError();
    }
    const ledgerKey = await prepareTaskTombstoneLedgerKey();
    // Already inside the write unit: use the InWriter form, never the
    // queue-entering export (it would wait on this very task).
    if (
      list.length &&
      getDb().transaction((tx) =>
        applyRemoteTasksInWriter(writer, tx, list, ledgerKey),
      )
    ) {
      void rescheduleLocalTaskNotificationsFromCache();
    }
    const pending = await pendingTaskIds(snapshot.authScope);
    const rows = await readCanonicalTaskRows(scope);
    // An old list is not evidence that a task created/edited/sent while the
    // request was in flight was deleted. Only reconcile stable preflight rows.
    const existing = rows.filter((row) => {
      const before = snapshot.rows.get(row.id);
      return before && before.projectId === row.projectId
        && before.updatedAt === row.updatedAt
        && !snapshot.pending.has(row.id) && !pending.has(row.id);
    });
    const staleIds = missingRemoteTaskIds(existing, list, {
      projectId: scope.projectId,
      projectIds: scope.spaceId ? existing.map((row) => row.projectId) : undefined,
    });
    if (!staleIds.length) return;
    const deletedAt = nowServerNaiveIso();
    const staleTombstones = staleIds.map((id) => ({ id, deleted_at: deletedAt }));
    if (
      getDb().transaction((tx) =>
        applyTaskTombstonesInWriter(writer, tx, staleTombstones, ledgerKey),
      )
    ) {
      void rescheduleLocalTaskNotificationsFromCache();
    }
  });
}

/**
 * Tombstone tasks inside an active write unit. Returns true when the caller
 * should reschedule local task notifications after the commit.
 */
export function applyTaskTombstonesInWriter(
  writer: SqliteWriter,
  tx: SqliteHandle,
  tombstones: Array<{ id: string; deleted_at?: string | null }>,
  ledgerKey: string,
): boolean {
  assertActiveWriter(writer);
  if (!tombstones.length) return false;
  const ledger = loadTaskTombstoneLedgerInWriter(tx, ledgerKey);
  let changed = false;
  for (const item of tombstones) {
    if (!item.id) continue;
    const deletedAt =
      typeof item.deleted_at === "string" && item.deleted_at.trim()
        ? item.deleted_at
        : nowServerNaiveIso();
    const existing = readLocalTaskRowInWriter(tx, item.id);
    const previousVersion = existing?.deletedAt ?? existing?.updatedAt ?? null;
    const ledgerVersion = ledger.entries.get(item.id) ?? null;
    const latestKnown =
      previousVersion && ledgerVersion
        ? compareTaskTimestamps(previousVersion, ledgerVersion) >= 0
          ? previousVersion
          : ledgerVersion
        : previousVersion ?? ledgerVersion;
    if (
      latestKnown &&
      compareTaskTimestamps(deletedAt, latestKnown) < 0
    ) {
      continue;
    }
    if (existing?.deletedAt === deletedAt && ledgerVersion === deletedAt) {
      continue;
    }
    if (existing) {
      tx
        .update(schema.tasks)
        .set({ deletedAt, updatedAt: deletedAt })
        .where(eq(schema.tasks.id, item.id))
        .run();
    }
    changed = mergeTaskLedgerTimestamp(ledger.entries, item.id, deletedAt) || changed;
  }
  if (changed) persistTaskTombstoneLedgerInWriter(tx, ledger);
  return changed || tombstones.some((item) => item.id);
}

export async function applyTaskTombstones(
  tombstones: Array<{ id: string; deleted_at?: string | null }>,
): Promise<void> {
  if (!tombstones.length) return;
  const ledgerKey = await prepareTaskTombstoneLedgerKey();
  const reschedule = await runForegroundSqliteWrite((writer) =>
    getDb().transaction((tx) =>
      applyTaskTombstonesInWriter(writer, tx, tombstones, ledgerKey),
    ),
  );
  if (reschedule) void rescheduleLocalTaskNotificationsFromCache();
}

/**
 * Clear tombstones only as part of an explicit server-authorized restore.
 * Active pull payloads intentionally cannot call this path.
 */
function clearTaskTombstoneLedgerInWriter(
  tx: SqliteHandle,
  ledgerKey: string,
  taskIds: Iterable<string>,
): void {
  const ledger = loadTaskTombstoneLedgerInWriter(tx, ledgerKey);
  let changed = false;
  for (const taskId of taskIds) {
    if (ledger.entries.delete(taskId)) changed = true;
  }
  if (changed) persistTaskTombstoneLedgerInWriter(tx, ledger);
}

/** Return whether a task is locally tombstoned, including a missing-row ledger entry. */
export function isTaskTombstonedInWriter(
  writer: SqliteWriter,
  tx: SqliteHandle,
  taskId: string,
  ledgerKey: string,
): boolean {
  assertActiveWriter(writer);
  const existing = readLocalTaskRowInWriter(tx, taskId);
  if (existing?.deletedAt != null) return true;
  return loadTaskTombstoneLedgerInWriter(tx, ledgerKey).entries.has(taskId);
}

type TaskRestoreInput = Partial<ApiTask> & {
  id: string;
  task_id?: string;
  task_ids?: string[];
  restored_at?: string | null;
  updated_at?: string | null;
};

/**
 * Apply the canonical result of `/api/tasks/{id}/restore` inside an active
 * write unit. Returns true when notifications should be rescheduled.
 */
export function applyTaskRestoreInWriter(
  writer: SqliteWriter,
  tx: SqliteHandle,
  restored: TaskRestoreInput,
  ledgerKey: string,
): boolean {
  assertActiveWriter(writer);
  if (!restored.id) return false;
  const ids = new Set<string>([
    restored.id,
    ...(typeof restored.task_id === "string" ? [restored.task_id] : []),
    ...(Array.isArray(restored.task_ids)
      ? restored.task_ids.filter((id): id is string => typeof id === "string")
      : []),
  ]);
  clearTaskTombstoneLedgerInWriter(tx, ledgerKey, ids);

  const restoredAt =
    (typeof restored.updated_at === "string" && restored.updated_at) ||
    (typeof restored.restored_at === "string" && restored.restored_at) ||
    nowServerNaiveIso();
  for (const taskId of ids) {
    const existing = readLocalTaskRowInWriter(tx, taskId);
    if (!existing) continue;
    tx
      .update(schema.tasks)
      .set({ deletedAt: null, updatedAt: restoredAt })
      .where(eq(schema.tasks.id, taskId))
      .run();
  }

  // The restore endpoint returns a compact batch acknowledgement.  If a
  // full task shape is supplied (for example after a follow-up GET), apply it
  // after clearing the ledger so the active upsert is allowed to insert rows.
  const candidate = restored as Record<string, unknown>;
  if (
    typeof candidate.title === "string" &&
    typeof candidate.project_id === "string"
  ) {
    applyRemoteTasksInWriter(
      writer,
      tx,
      [
        {
          ...(candidate as unknown as ApiTask),
          deleted_at: null,
          updated_at:
            (candidate.updated_at as string | null | undefined) ?? restoredAt,
        },
      ],
      ledgerKey,
    );
  }
  return true;
}

export async function applyTaskRestore(restored: TaskRestoreInput): Promise<void> {
  if (!restored.id) return;
  const ledgerKey = await prepareTaskTombstoneLedgerKey();
  const reschedule = await runForegroundSqliteWrite((writer) =>
    getDb().transaction((tx) =>
      applyTaskRestoreInWriter(writer, tx, restored, ledgerKey),
    ),
  );
  if (reschedule) void rescheduleLocalTaskNotificationsFromCache();
}

function buildLocalTask(
  data: Record<string, unknown>,
  id = randomId(),
): ApiTask {
  // サーバーと同じTZ指定なしUTC表記にする（表記が混ざると並び順が揺れる）。
  const now = nowServerNaiveIso();
  const metadata = objectPayload(taskMetadataInput(data));
  const taskMetadata = metadataWithAutoClose(
    metadata,
    data.auto_close_on_due,
  );
  const nextStatus = normalizeTaskStatus(data.status ?? "open");
  const completedAt =
    data.completed_at !== undefined
      ? ((data.completed_at as string | null) ?? null)
      : nextStatus === "closed"
        ? now
        : null;
  const assigneeIds = Array.isArray(data.assignee_ids)
    ? data.assignee_ids.filter(
        (value): value is string =>
          typeof value === "string" && Boolean(value.trim()),
      )
    : [];
  return {
    id,
    project_id: String(data.project_id ?? ""),
    title: String(data.title ?? ""),
    description: (data.description as string | null) ?? null,
    status: nextStatus,
    priority: String(data.priority ?? "medium"),
    start_at: (data.start_at as string | null) ?? null,
    end_at: (data.end_at as string | null) ?? null,
    all_day: Boolean(data.all_day),
    auto_close_on_due: data.auto_close_on_due === true,
    reminder_offsets: (data.reminder_offsets as number[] | undefined) ?? [],
    notifications_enabled:
      (data.notifications_enabled as boolean | undefined) ?? true,
    source: String(data.source ?? "mobile"),
    created_by: null,
    completed_at: completedAt,
    estimated_hours:
      typeof data.estimated_hours === "number" ? data.estimated_hours : null,
    parent_task_id: (data.parent_task_id as string | null) ?? null,
    created_at: now,
    updated_at: now,
    metadata: taskMetadata,
    assignees: assigneeIds.map((userId, index) => ({
      id: `local-${id}-${userId}`,
      task_id: id,
      user_id: userId,
      is_primary: index === 0,
    })),
    assignees_complete: Array.isArray(data.assignee_ids),
    tags: cachedTaskTags(taskMetadata),
    tags_complete: Array.isArray(data.tag_ids),
    sort_order:
      typeof data.sort_order === "number" ? data.sort_order : undefined,
  };
}

async function nextTopSortOrder(): Promise<number> {
  // Server contract: top-level tasks share the readable ALL scope order.
  const local = await tasksRepo.listLocal(null);
  const orders = local
    .filter((task) => !task.parent_task_id)
    .map((task) => task.sort_order)
    .filter((value): value is number => typeof value === "number");
  return orders.length > 0 ? Math.min(...orders) - 1 : 0;
}

function localUpdatePatch(
  data: Record<string, unknown>,
  currentMetadata?: unknown,
) {
  const patch: Partial<typeof schema.tasks.$inferInsert> = {
    updatedAt: new Date().toISOString(),
  };
  if ("project_id" in data) patch.projectId = String(data.project_id ?? "");
  if ("title" in data) patch.title = String(data.title ?? "");
  if ("description" in data)
    patch.description = (data.description as string | null) ?? null;
  if ("status" in data) {
    patch.status = normalizeTaskStatus(data.status ?? "open");
    patch.completedAt =
      patch.status === "closed" ? new Date().toISOString() : null;
  }
  if ("priority" in data)
    patch.priority = (data.priority as string | null) ?? null;
  if ("start_at" in data)
    patch.startAt = (data.start_at as string | null) ?? null;
  if ("end_at" in data) patch.endAt = (data.end_at as string | null) ?? null;
  if ("all_day" in data) patch.allDay = Boolean(data.all_day);
  if ("auto_close_on_due" in data) {
    const enabled = Boolean(data.auto_close_on_due);
    const metadata =
      currentMetadata &&
      typeof currentMetadata === "object" &&
      !Array.isArray(currentMetadata)
        ? (currentMetadata as Record<string, unknown>)
        : {};
    patch.taskMetadata = metadataWithAutoClose(metadata, enabled);
    if (autoCloseColumn()) {
      (patch as Record<string, unknown>).autoCloseOnDue = enabled;
    }
  }
  if ("reminder_offsets" in data)
    patch.reminderOffsets = data.reminder_offsets as unknown;
  if ("notifications_enabled" in data) {
    patch.notificationsEnabled = Boolean(data.notifications_enabled);
  }
  if ("completed_at" in data) {
    patch.completedAt = (data.completed_at as string | null) ?? null;
  }
  if ("estimated_hours" in data) {
    const value = data.estimated_hours;
    patch.estimatedHours =
      typeof value === "number" && Number.isFinite(value) ? value : null;
  }
  if ("parent_task_id" in data) {
    patch.parentTaskId = (data.parent_task_id as string | null) ?? null;
  }
  if ("sort_order" in data) {
    patch.sortOrder =
      typeof data.sort_order === "number" ? data.sort_order : null;
  }
  if ("metadata" in data) {
    const metadataPatch = objectPayload(taskMetadataInput(data));
    const nextMetadata = mergeTaskAgentMetadataPatch(objectPayload(currentMetadata), metadataPatch);
    patch.taskMetadata =
      "auto_close_on_due" in data
        ? metadataWithAutoClose(nextMetadata, data.auto_close_on_due)
        : nextMetadata;
  } else if (Object.prototype.hasOwnProperty.call(data, "task_metadata")) {
    const metadataPatch = objectPayload(taskMetadataInput(data));
    const nextMetadata = mergeTaskAgentMetadataPatch(objectPayload(currentMetadata), metadataPatch);
    patch.taskMetadata =
      "auto_close_on_due" in data
        ? metadataWithAutoClose(nextMetadata, data.auto_close_on_due)
        : nextMetadata;
  }
  return patch;
}

// ---------- task_detail_cache（詳細スナップショットの永続キャッシュ） ----------
// SQLite 本体行に存在しない集約フィールド（comments / subtasks / assignees /
// 添付一覧）を最終同期時点で保持し、オフライン・取得失敗時に補完する。
// filer_dir_cache と同様、SQLite 実装を注入するがテストではメモリ double へ
// 差し替えられるよう抽象化する。
type SqliteLike = {
  runSync: (sql: string, params?: unknown[]) => unknown;
  getFirstSync: (sql: string, params?: unknown[]) => unknown;
  execSync: (sql: string) => unknown;
};

type TaskDetailCacheRow = {
  payload_json?: string | null;
  cached_at?: string | null;
};

const TASK_DETAIL_CACHE_LIMIT = 500;

export type TaskDetailSnapshotStore = {
  read(cacheKey: string): { payload: unknown; cachedAt: string } | undefined;
  write(cacheKey: string, payload: unknown): void;
  clearAll(): void;
};

export function createSqliteTaskDetailCache(deps?: {
  getDb?: () => SqliteLike;
  ensure?: () => void;
}): TaskDetailSnapshotStore {
  const getDbFn =
    deps?.getDb ??
    (() => {
       
      const { getSqlite } = require("../db/client") as {
        getSqlite: () => SqliteLike;
      };
      return getSqlite();
    });
  const ensure =
    deps?.ensure ??
    (() => {
       
      const { ensureSchema } = require("../db/migrate") as {
        ensureSchema: () => void;
      };
      ensureSchema();
    });

  let ensured = false;
  const prepare = (): SqliteLike | null => {
    try {
      const db = getDbFn();
      if (!ensured) {
        ensure();
        ensured = true;
      }
      return db;
    } catch {
      return null;
    }
  };

  return {
    read(cacheKey) {
      const db = prepare();
      if (!db) return undefined;
      try {
        const row = db.getFirstSync(
          `SELECT payload_json, cached_at FROM task_detail_cache WHERE cache_key = ?;`,
          [cacheKey],
        ) as TaskDetailCacheRow | null | undefined;
        if (!row || row.payload_json == null) return undefined;
        return {
          payload: JSON.parse(row.payload_json),
          cachedAt: row.cached_at ?? "",
        };
      } catch {
        return undefined;
      }
    },

    write(cacheKey, payload) {
      const db = prepare();
      if (!db) return;
      try {
        const cachedAt = new Date().toISOString();
        db.runSync(
          `INSERT INTO task_detail_cache (cache_key, payload_json, cached_at)
           VALUES (?, ?, ?)
           ON CONFLICT(cache_key) DO UPDATE SET
             payload_json = excluded.payload_json,
             cached_at = excluded.cached_at;`,
          [cacheKey, JSON.stringify(payload), cachedAt],
        );
        // 上限超過分を cached_at 昇順（古い順）に削除する。
        const countRow = db.getFirstSync(
          `SELECT COUNT(*) AS n FROM task_detail_cache;`,
        ) as { n?: number } | undefined;
        const total = countRow?.n ?? 0;
        if (total > TASK_DETAIL_CACHE_LIMIT) {
          db.runSync(
            `DELETE FROM task_detail_cache WHERE cache_key IN (
               SELECT cache_key FROM task_detail_cache
               ORDER BY cached_at ASC LIMIT ?
             );`,
            [total - TASK_DETAIL_CACHE_LIMIT],
          );
        }
      } catch {
        // 永続化はベストエフォート。失敗しても本体動作は継続する。
      }
    },

    clearAll() {
      const db = prepare();
      if (!db) return;
      try {
        db.execSync(`DELETE FROM task_detail_cache;`);
      } catch {
        // no-op
      }
    },
  };
}

const taskDetailSnapshotStore = createSqliteTaskDetailCache();

type TaskTagCatalogPayload = {
  version: 1;
  projectId: string;
  tags: Tag[];
};

function taskTagCatalogKey(
  projectId: string,
  identity: TaskListIdentity,
): string {
  return `task-tag-catalog:v1:${JSON.stringify([
    identity.authScope ?? null,
    identity.serverFingerprint,
    projectId,
  ])}`;
}

function normalizeProjectTaskTagCatalog(
  value: unknown,
  projectId: string,
): Tag[] | undefined {
  if (!Array.isArray(value)) return undefined;
  const tags: Tag[] = [];
  for (const item of value) {
    if (
      !item ||
      typeof item !== "object" ||
      typeof (item as Record<string, unknown>).id !== "string" ||
      typeof (item as Record<string, unknown>).name !== "string" ||
      (item as Record<string, unknown>).project_id !== projectId
    ) {
      return undefined;
    }
    tags.push(safeTaskTagName(item as ApiTaskTag));
  }
  return tags;
}

function readTaskTagCatalogForIdentity(
  projectId: string,
  identity: TaskListIdentity,
): Tag[] | undefined {
  const hit = taskDetailSnapshotStore.read(taskTagCatalogKey(projectId, identity));
  if (!hit || !hit.payload || typeof hit.payload !== "object") return undefined;
  const payload = hit.payload as Partial<TaskTagCatalogPayload>;
  if (payload.version !== 1 || payload.projectId !== projectId) return undefined;
  return normalizeProjectTaskTagCatalog(payload.tags, projectId);
}

/** Apply the project catalogue to the Task's existing membership IDs only. */
export function mergeTaskTagsWithCatalog(
  task: ApiTask,
  catalog: Tag[] | undefined,
): ApiTask {
  if (!catalog || !Array.isArray(task.tags)) return task;
  const catalogById = new Map(catalog.map((tag) => [tag.id, tag]));
  return {
    ...task,
    tags: task.tags.map(
      (tag) =>
        catalogById.get(tag.id) ?? {
          id: tag.id,
          project_id: task.project_id,
          name: "",
        },
    ),
  };
}

async function mergeTaskWithSavedTagCatalog(task: ApiTask): Promise<ApiTask> {
  let identity: TaskListIdentity;
  try {
    identity = await readTaskListIdentity();
  } catch {
    return task;
  }
  const catalog = readTaskTagCatalogForIdentity(task.project_id, identity);
  try {
    if (!sameTaskListIdentity(await readTaskListIdentity(), identity)) return task;
  } catch {
    return task;
  }
  return mergeTaskTagsWithCatalog(task, catalog);
}

export function taskSnapshotKey(taskId: string): string {
  return `task:${taskId}`;
}

export function attachmentsSnapshotKey(taskId: string): string {
  return `attachments:${taskId}`;
}

export function writeTaskSnapshot(task: ApiTask): void {
  if (!task?.id) return;
  taskDetailSnapshotStore.write(taskSnapshotKey(task.id), task);
}

export function readTaskSnapshot(
  taskId: string,
): { task: ApiTask; cachedAt: string } | undefined {
  const hit = taskDetailSnapshotStore.read(taskSnapshotKey(taskId));
  if (!hit) return undefined;
  return { task: hit.payload as ApiTask, cachedAt: hit.cachedAt };
}

export function writeAttachmentsSnapshot(
  taskId: string,
  attachments: TaskAttachment[],
): void {
  taskDetailSnapshotStore.write(attachmentsSnapshotKey(taskId), attachments);
}

export function readAttachmentsSnapshot(
  taskId: string,
): { attachments: TaskAttachment[]; cachedAt: string } | undefined {
  const hit = taskDetailSnapshotStore.read(attachmentsSnapshotKey(taskId));
  if (!hit) return undefined;
  return {
    attachments: (hit.payload as TaskAttachment[]) ?? [],
    cachedAt: hit.cachedAt,
  };
}

/**
 * オフライン・取得失敗時、SQLite 本体行（local）へスナップショットの集約
 * フィールドだけを補完する。本体フィールドは local を正とし、鮮度逆転を避ける。
 * comments / subtasks / assignees は SQLite に持たないため snapshot 側で補う。
 */
export function mergeTaskSnapshotAggregates(
  local: ApiTask,
  snapshot: ApiTask | undefined,
): ApiTask {
  if (!snapshot) {
    const hasLegacyIdName = (local.tags ?? []).some(
      (tag) => tag.name.trim() === tag.id,
    );
    return hasLegacyIdName
      ? { ...local, tags: normalizeTaskTagList(local.tags) }
      : local;
  }
  const localAssignees = Array.isArray(local.assignees) ? local.assignees : [];
  const snapshotAssignees = Array.isArray(snapshot.assignees)
    ? snapshot.assignees
    : [];
  const localAssigneesComplete =
    local.assignees_complete === true ||
    (local.assignees_complete === undefined && localAssignees.length > 0);
  const snapshotAssigneesComplete =
    snapshot.assignees_complete === true ||
    (snapshot.assignees_complete === undefined && snapshotAssignees.length > 0);
  const localTags = Array.isArray(local.tags) ? local.tags : [];
  const snapshotTags = Array.isArray(snapshot.tags) ? snapshot.tags : [];
  const localTagsComplete =
    local.tags_complete === true ||
    (local.tags_complete === undefined && localTags.length > 0);
  const snapshotTagsComplete =
    snapshot.tags_complete === true ||
    (snapshot.tags_complete === undefined && snapshotTags.length > 0);
  const normalizedLocalTags = normalizeTaskTagList(localTags);
  const normalizedSnapshotTags = normalizeTaskTagList(snapshotTags);
  const snapshotTagsById = new Map(
    normalizedSnapshotTags
      .filter((tag) => tag.name.trim() && tag.name.trim() !== tag.id)
      .map((tag) => [tag.id, tag]),
  );
  const localTagsWithCachedNames = normalizedLocalTags.map((tag) => {
    if (tag.name.trim() && tag.name.trim() !== tag.id) return tag;
    const cached = snapshotTagsById.get(tag.id);
    return cached ? { ...tag, name: cached.name } : tag;
  });
  const tags = localTagsComplete
    ? localTagsWithCachedNames
    : snapshotTagsComplete
      ? normalizedSnapshotTags
      : localTagsWithCachedNames;
  return {
    ...local,
    comments: local.comments ?? snapshot.comments,
    subtasks: local.subtasks ?? snapshot.subtasks,
    assignees:
      localAssigneesComplete
        ? localAssignees
        : snapshotAssigneesComplete
          ? snapshotAssignees
          : localAssignees,
    assignees_complete:
      localAssigneesComplete || snapshotAssigneesComplete
        ? true
        : local.assignees_complete ?? snapshot.assignees_complete,
    tags,
    tags_complete:
      localTagsComplete || snapshotTagsComplete
        ? true
        : local.tags_complete ?? snapshot.tags_complete,
  };
}

export function mergeTaskUpdateAggregates(
  local: ApiTask,
  snapshot: ApiTask | undefined,
  data: Record<string, unknown>,
): ApiTask {
  const merged = mergeTaskSnapshotAggregates(local, snapshot);
  let next = merged;
  if (Array.isArray(data.assignee_ids)) {
    const previousByUserId = new Map(
      (snapshot?.assignees ?? []).map((assignee) => [
        assignee.user_id,
        assignee,
      ]),
    );
    const assignees = data.assignee_ids
      .filter((value): value is string => typeof value === "string")
      .filter((value, index, values) => values.indexOf(value) === index)
      .map<TaskAssignee>((userId, index) => ({
        ...(previousByUserId.get(userId) ?? {}),
        id: previousByUserId.get(userId)?.id ?? `local-${local.id}-${userId}`,
        task_id: local.id,
        user_id: userId,
        is_primary: index === 0,
      }));
    next = { ...next, assignees, assignees_complete: true };
  }
  if (Array.isArray(data.tag_ids)) {
    const previousById = new Map<string, Tag>();
    for (const tag of normalizeTaskTagList([
      ...(merged.tags ?? []),
      ...(snapshot?.tags ?? []),
    ])) {
      if (tag.name.trim() && tag.name.trim() !== tag.id && !previousById.has(tag.id)) {
        previousById.set(tag.id, tag);
      }
    }
    const tags = data.tag_ids
      .filter((value): value is string => typeof value === "string")
      .filter((value, index, values) => values.indexOf(value) === index)
      .map<Tag>((tagId) =>
        previousById.get(tagId) ?? {
          id: tagId,
          project_id: local.project_id,
          name: "",
        },
      ).map(safeTaskTagName);
    next = { ...next, tags, tags_complete: true };
  }
  return next;
}

export const tasksRepo = {
  /** Read the saved full project tag catalogue without waiting for the server. */
  async readTagCatalog(projectId: string): Promise<Tag[] | undefined> {
    let identity: TaskListIdentity;
    try {
      identity = await readTaskListIdentity();
    } catch {
      return undefined;
    }
    const catalog = readTaskTagCatalogForIdentity(projectId, identity);
    try {
      return sameTaskListIdentity(await readTaskListIdentity(), identity)
        ? catalog
        : undefined;
    } catch {
      return undefined;
    }
  },

  /** Fetch and persist a canonical catalogue only while its auth/server scope is current. */
  async listTags(projectId: string): Promise<Tag[]> {
    let identity: TaskListIdentity | undefined;
    try {
      identity = await readTaskListIdentity();
    } catch {
      // The API may still be usable, but without a stable scope its result is
      // never persisted to the local catalogue.
    }
    const remoteTags = await taskApi.listTags(projectId);
    const catalog = normalizeProjectTaskTagCatalog(remoteTags, projectId);
    if (!identity || !catalog) return remoteTags;

    const currentIdentity = await readTaskListIdentity();
    if (!sameTaskListIdentity(currentIdentity, identity)) {
      throw new TaskListScopeChangedError();
    }
    taskDetailSnapshotStore.write(taskTagCatalogKey(projectId, identity), {
      version: 1,
      projectId,
      tags: catalog,
    } satisfies TaskTagCatalogPayload);
    notifyTaskListRefresh(identity.authScope);
    return catalog;
  },

  /** List from local cache only. */
  async listLocal(projectId?: string | null): Promise<ApiTask[]> {
    const authScope = authScopeForToken(await getToken());
    const db = getDb();
    const base = db
      .select({
        task: schema.tasks,
        projectName: schema.projects.name,
        projectMetadata: schema.projects.projectMetadata,
        projectOwnerId: schema.projects.ownerId,
        projectSlug: schema.projects.slug,
        projectIsParticipating: schema.projects.isParticipating,
      })
      .from(schema.tasks)
      .leftJoin(
        schema.projects,
        eq(schema.tasks.projectId, schema.projects.id),
      );
    // archived はサーバー一覧（Task.archived_at.is_(None)）にも出ない。
    // ローカルだけ含めると、供給元がローカルかサーバーかで件数と並びがずれる。
    const rows = projectId
      ? await base
          .where(
            and(
              eq(schema.tasks.projectId, projectId),
              isNull(schema.tasks.deletedAt),
              isNull(schema.tasks.archivedAt),
              isNull(schema.projects.deletedAt),
              isNotNull(schema.projects.id),
            ),
          )
          .orderBy(desc(schema.tasks.updatedAt))
      : await base
          .where(
            and(
              isNull(schema.tasks.deletedAt),
              isNull(schema.tasks.archivedAt),
              isNull(schema.projects.deletedAt),
              isNotNull(schema.projects.id),
            ),
          )
          .orderBy(desc(schema.tasks.updatedAt));
    if (authScopeForToken(await getToken()) !== authScope) {
      throw new TaskListScopeChangedError();
    }
    const tasks = rows
      .filter((row) => isParticipatingProject({
        owner_id: row.projectOwnerId,
        slug: row.projectSlug ?? "",
        is_participating: row.projectIsParticipating,
      }, authScope))
      .map((row) =>
        toApiShape(
          row.task,
          row.projectName,
          extractProjectColor(row.projectMetadata),
        ),
      )
      .sort((a, b) => {
        const aSort =
          typeof a.sort_order === "number"
            ? a.sort_order
            : Number.POSITIVE_INFINITY;
        const bSort =
          typeof b.sort_order === "number"
            ? b.sort_order
            : Number.POSITIVE_INFINITY;
        if (aSort !== bSort) return aSort - bSort;
        const projectOrder = String(a.project_id ?? "").localeCompare(
          String(b.project_id ?? ""),
        );
        if (projectOrder !== 0) return projectOrder;
        const aParent = a.parent_task_id;
        const bParent = b.parent_task_id;
        if (aParent == null && bParent != null) return -1;
        if (aParent != null && bParent == null) return 1;
        const parentOrder = String(aParent ?? "").localeCompare(
          String(bParent ?? ""),
        );
        if (parentOrder !== 0) return parentOrder;
        const createdOrder = String(a.created_at ?? "").localeCompare(
          String(b.created_at ?? ""),
        );
        return createdOrder !== 0 ? createdOrder : a.id.localeCompare(b.id);
      });
    let identity: TaskListIdentity;
    try {
      identity = await readTaskListIdentity();
    } catch {
      return tasks;
    }
    if (
      typeof getTokenAuthScope === "function" &&
      identity.authScope !== authScope
    ) {
      throw new TaskListScopeChangedError();
    }
    const projectIds = [...new Set(tasks.map((task) => task.project_id))];
    const catalogs = new Map<string, Tag[]>();
    for (const taskProjectId of projectIds) {
      const catalog = readTaskTagCatalogForIdentity(taskProjectId, identity);
      if (catalog !== undefined) catalogs.set(taskProjectId, catalog);
    }
    let currentIdentity: TaskListIdentity;
    try {
      currentIdentity = await readTaskListIdentity();
    } catch {
      return tasks;
    }
    if (!sameTaskListIdentity(currentIdentity, identity)) {
      throw new TaskListScopeChangedError();
    }
    return tasks.map((task) =>
      mergeTaskTagsWithCatalog(task, catalogs.get(task.project_id)),
    );
  },

  /**
   * ローカル読み取りを正とし、フル取得は空初回・明示refresh・60秒throttleのみ。
   * 鮮度はタブ側の runSync（デルタ同期）が担保する。
   */
  async list(
    projectId?: string | null,
    options?: { force?: boolean },
  ): Promise<ApiTask[]> {
    const local = await this.listLocal(projectId);
    const force = options?.force ?? false;
    if (force && !(await canUseServer())) return local;
    if (force) {
      try {
        const identity = await readTaskListIdentity();
        const key = taskListRefreshKey(
          `project:${projectId ?? "all"}`,
          identity,
        );
        const flight = scheduleBackgroundTaskListRefresh(
          key,
          identity,
          local.length === 0,
          true,
          () => this.refresh(projectId, identity),
        );
        if (!flight) return local;
        await flight;
        const refreshed = await this.listLocal(projectId);
        if (!sameTaskListIdentity(await readTaskListIdentity(), identity)) {
          throw new TaskListScopeChangedError();
        }
        return refreshed;
      } catch (error) {
        if (error instanceof TaskListScopeChangedError) throw error;
        if (local.length === 0) throw error;
        return local;
      }
    }
    void readTaskListIdentity()
      .then(async (identity) => {
        if (!sameTaskListIdentity(await readTaskListIdentity(), identity)) return;
        const key = taskListRefreshKey(
          `project:${projectId ?? "all"}`,
          identity,
        );
        scheduleBackgroundTaskListRefresh(
          key,
          identity,
          local.length === 0,
          false,
          () => this.refresh(projectId, identity),
        );
      })
      .catch(() => undefined);
    return local;
  },

  async listLocalBySpace(spaceId: string): Promise<ApiTask[]> {
    const authScope = authScopeForToken(await getToken());
    const all = await this.listLocal(null);
    const db = getDb();
    const projects = await db
      .select()
      .from(schema.projects)
      .where(
        and(
          eq(schema.projects.spaceId, spaceId),
          isNull(schema.projects.deletedAt),
        ),
      );
    if (authScopeForToken(await getToken()) !== authScope) {
      throw new TaskListScopeChangedError();
    }
    const projectIds = new Set(projects.map((project) => project.id));
    return all.filter((task) => projectIds.has(task.project_id));
  },

  async listByScope(
    scope: {
      project_id?: string | null;
      space_id?: string | null;
    } = {},
    options?: { force?: boolean },
  ): Promise<ApiTask[]> {
    if (scope.project_id) return this.list(scope.project_id, options);
    const local = scope.space_id
      ? await this.listLocalBySpace(scope.space_id)
      : await this.listLocal(null);
    const force = options?.force ?? false;
    if (force && !(await canUseServer())) return local;
    if (force) {
      try {
        const identity = await readTaskListIdentity();
        const key = taskListRefreshKey(
          `scope:${scope.space_id ?? "all"}`,
          identity,
        );
        const refresh = async () => {
          const reconciliationScope = { spaceId: scope.space_id };
          const snapshot = await captureTaskListSnapshot(
            reconciliationScope,
            identity,
          );
          const list = await taskApi.listTasksByScope({
            ...(scope.space_id ? { space_id: scope.space_id } : {}),
          });
          await applyCanonicalTaskList(list, reconciliationScope, snapshot);
          notifyTaskListRefresh(snapshot.authScope);
        };
        const flight = scheduleBackgroundTaskListRefresh(
          key,
          identity,
          local.length === 0,
          true,
          refresh,
        );
        if (!flight) return local;
        await flight;
        const refreshed = scope.space_id
          ? this.listLocalBySpace(scope.space_id)
          : this.listLocal(null);
        const value = await refreshed;
        if (!sameTaskListIdentity(await readTaskListIdentity(), identity)) {
          throw new TaskListScopeChangedError();
        }
        return value;
      } catch (error) {
        if (error instanceof TaskListScopeChangedError) throw error;
        if (local.length === 0) throw error;
        return local;
      }
    }
    void readTaskListIdentity()
      .then(async (identity) => {
        if (!sameTaskListIdentity(await readTaskListIdentity(), identity)) return;
        const key = taskListRefreshKey(
          `scope:${scope.space_id ?? "all"}`,
          identity,
        );
        scheduleBackgroundTaskListRefresh(
          key,
          identity,
          local.length === 0,
          false,
          async () => {
            const reconciliationScope = { spaceId: scope.space_id };
            const snapshot = await captureTaskListSnapshot(
              reconciliationScope,
              identity,
            );
            const list = await taskApi.listTasksByScope({
              ...(scope.space_id ? { space_id: scope.space_id } : {}),
            });
            await applyCanonicalTaskList(list, reconciliationScope, snapshot);
            notifyTaskListRefresh(snapshot.authScope);
          },
        );
      })
      .catch(() => undefined);
    return local;
  },

  subscribeListRefresh(listener: (event: TaskListRefreshEvent) => void): () => void {
    taskListRefreshListeners.add(listener);
    return () => taskListRefreshListeners.delete(listener);
  },

  /** Fetch from server and upsert into SQLite. */
  async refresh(
    projectId?: string | null,
    expectedIdentity?: TaskListIdentity,
  ): Promise<ApiTask[]> {
    const scope = { projectId };
    const snapshot = await captureTaskListSnapshot(scope, expectedIdentity);
    const list = projectId
      ? await taskApi.listTasks(projectId)
      : await taskApi.listAllTasks();
    await applyCanonicalTaskList(list, scope, snapshot);
    notifyTaskListRefresh(snapshot.authScope);
    return list;
  },

  async getLocal(taskId: string): Promise<ApiTask | null> {
    const db = getDb();
    const rows = await db
      .select({
        task: schema.tasks,
        projectName: schema.projects.name,
        projectMetadata: schema.projects.projectMetadata,
      })
      .from(schema.tasks)
      .leftJoin(schema.projects, eq(schema.tasks.projectId, schema.projects.id))
      .where(
        and(
          eq(schema.tasks.id, taskId),
          isNull(schema.tasks.deletedAt),
          isNull(schema.projects.deletedAt),
          isNotNull(schema.projects.id),
        ),
      );
    if (!rows[0]) return null;
    const local = toApiShape(
      rows[0].task,
      rows[0].projectName,
      extractProjectColor(rows[0].projectMetadata),
    );
    return mergeTaskWithSavedTagCatalog(local);
  },

  async get(taskId: string): Promise<ApiTask | null> {
    const local = await this.getLocal(taskId);
    if (await canUseServer()) {
      try {
        const response = await taskApi.getTask(taskId);
        const remote = Array.isArray(response.tags)
          ? { ...response, tags: normalizeTaskTagList(response.tags) }
          : response;
        await applyRemoteTasks([remote]);
        // 詳細レスポンス全体をスナップショットへ保存し、オフライン補完に使う。
        writeTaskSnapshot(remote);
        return remote;
      } catch (error) {
        if (!local) throw error;
      }
    }
    // オフライン・取得失敗時は SQLite 行へスナップショットの集約フィールドを補完。
    if (!local) return null;
    const snapshot = readTaskSnapshot(taskId);
    return mergeTaskSnapshotAggregates(local, snapshot?.task);
  },

  async create(data: Record<string, unknown>): Promise<ApiTask> {
    const token = await getToken();
    const hasToken = Boolean(token);
    const authScope = authScopeForToken(token);
    const sortOrder =
      typeof data.sort_order === "number"
        ? data.sort_order
        : await runForegroundSqliteWrite(() => nextTopSortOrder());
    const createData: Record<string, unknown> = {
      ...data,
      sort_order: sortOrder,
    };
    if (await canUseServerForTaskMutation(hasToken)) {
      try {
        const created = await taskApi.createTask(
          canonicalTaskMutationPayload(createData),
        );
        await applyRemoteTasks([created]);
        return created;
      } catch (error) {
        if (!shouldQueueTaskMutation(error)) throw error;
        // Transport/401 failures fall back to local-first below.  The API
        // client emits the reauth notification for a terminal 401.
      }
    }

    const existingMetadata = objectPayload(taskMetadataInput(createData));
    const localMetadata = {
      ...existingMetadata,
      mobile_sync_status: hasToken ? "pending" : "local_only",
    };
    const local = buildLocalTask({
      ...createData,
      // Keep both aliases in the local input while older callers still use
      // `metadata`; the canonical alias wins in taskMetadataInput().
      metadata: localMetadata,
      task_metadata: localMetadata,
    });
    let wakeScope: string | null = null;
    const createLedgerKey = await prepareTaskTombstoneLedgerKey();
    await runForegroundSqliteWrite(async (writer) => {
      getDb().transaction((tx) =>
        applyRemoteTasksInWriter(writer, tx, [local], createLedgerKey),
      );
      void rescheduleLocalTaskNotificationsFromCache();
      if (hasToken) {
        const opId = await enqueueOutbox({
          table: "tasks",
          action: "create",
          entityId: local.id,
          ...authScopeOption(authScope),
          payload: buildTaskCreatePayload(createData),
        });
        wakeScope = await getOutboxMutationWakeScope(opId);
      }
    });
    notifyMutationQueued(wakeScope);
    return local;
  },

  async update(
    taskId: string,
    data: Record<string, unknown>,
  ): Promise<ApiTask> {
    const token = await getToken();
    const hasToken = Boolean(token);
    const authScope = authScopeForToken(token);
    let shouldQueue = false;
    if (await canUseServerForTaskMutation(hasToken)) {
      try {
        const updated = await taskApi.updateTask(
          taskId,
          canonicalTaskMutationPayload(data),
        );
        const updateLedgerKey = await prepareTaskTombstoneLedgerKey();
        const updatedWithAggregates = await runForegroundSqliteWrite(async (writer) => {
          const previousSnapshot = readTaskSnapshot(taskId)?.task;
          const mergedUpdated = mergeTaskUpdateAggregates(
            updated,
            previousSnapshot,
            data,
          );
          // PATCH responses are compact on older API versions and may omit
          // comments/subtasks or the assignee aggregate.  Keep those detail
          // fields from the last full GET while honoring an explicit [] from
          // a current response as an authoritative clear.
          getDb().transaction((tx) =>
            applyRemoteTasksInWriter(writer, tx, [mergedUpdated], updateLedgerKey),
          );
          void rescheduleLocalTaskNotificationsFromCache();
          writeTaskSnapshot(mergedUpdated);
          return mergedUpdated;
        });
        return updatedWithAggregates;
      } catch (error) {
        if (
          error instanceof TaskCompletionCancelledError ||
          (isApiHttpError(error) && error.status === 409)
        ) {
          throw error;
        }
        if (!shouldQueueTaskMutation(error)) throw error;
        shouldQueue = hasToken;
      }
    } else {
      shouldQueue = hasToken;
    }

    let wakeScope: string | null = null;
    const queuedLedgerKey = await prepareTaskTombstoneLedgerKey();
    const merged = await runForegroundSqliteWrite(async () => {
      const db = getDb();
      const before = (
        await db.select().from(schema.tasks).where(eq(schema.tasks.id, taskId))
      )[0];
      const tombstoneLedger = db.transaction((tx) =>
        loadTaskTombstoneLedgerInWriter(tx, queuedLedgerKey),
      );
      if (before?.deletedAt != null || tombstoneLedger.entries.has(taskId)) {
        throw new Error("削除済みタスクは更新できません。復元操作が必要です");
      }
      const requestedProjectId =
        typeof data.project_id === "string" ? data.project_id : null;
      const projectWillChange =
        requestedProjectId !== null &&
        before?.projectId !== undefined &&
        requestedProjectId !== String(before.projectId);
      if (projectWillChange && before) {
        const children = await db
          .select({ id: schema.tasks.id })
          .from(schema.tasks)
          .where(
            and(
              eq(schema.tasks.parentTaskId, taskId),
              isNull(schema.tasks.deletedAt),
            ),
          );
        if (children.length > 0) {
          throw new Error(
            "子タスクがある親タスクは別のプロジェクトへ移動できません",
          );
        }
      }
      const localPatch = localUpdatePatch(data, before?.taskMetadata);
      if (projectWillChange && !("parent_task_id" in data)) {
        // Keep offline optimistic state aligned with the server move invariant:
        // a task moved without an explicit destination parent becomes top-level.
        localPatch.parentTaskId = null;
      }
      await db
        .update(schema.tasks)
        .set(localPatch)
        .where(eq(schema.tasks.id, taskId));
      if (shouldQueue) {
        const opId = await enqueueOutbox({
          table: "tasks",
          action: "update",
          entityId: taskId,
          ...authScopeOption(authScope),
          payload: canonicalTaskMutationPayload(data),
          baseUpdatedAt: before?.updatedAt ?? null,
        });
        wakeScope = await getOutboxMutationWakeScope(opId);
      }
      const after = (
        await db.select().from(schema.tasks).where(eq(schema.tasks.id, taskId))
      )[0];
      const local = after
        ? toApiShape(after)
        : buildLocalTask({ ...data, title: data.title ?? "" }, taskId);
      const previousSnapshot = readTaskSnapshot(taskId)?.task;
      const mergedLocal = mergeTaskUpdateAggregates(
        local,
        previousSnapshot,
        data,
      );
      writeTaskSnapshot(mergedLocal);
      return mergedLocal;
    });
    notifyMutationQueued(wakeScope);
    void rescheduleLocalTaskNotificationsFromCache();
    return merged;
  },

  /** Restore a server deletion batch, or queue the explicit restore offline. */
  async restore(
    taskId: string,
    deletionBatchId?: string | null,
  ): Promise<ApiTask> {
    const token = await getToken();
    const hasToken = Boolean(token);
    const authScope = authScopeForToken(token);
    if (await canUseServerForTaskMutation(hasToken)) {
      try {
        const response = await taskApi.restoreTask(taskId, deletionBatchId);
        await applyTaskRestore(response);
        // The restore response is intentionally compact (it represents the
        // whole deletion batch).  Rehydrate the root task before returning it.
        try {
          const restored = await taskApi.getTask(taskId);
          await applyTaskRestore(restored);
          return restored;
        } catch {
          const local = await this.getLocal(taskId);
          if (local) return local;
        }
        const local = await this.getLocal(taskId);
        if (local) return local;
        throw new Error("復元されたタスクを取得できませんでした");
      } catch (error) {
        if (!shouldQueueTaskMutation(error)) throw error;
      }
    }

    if (!hasToken) {
      throw new OfflineWriteError("タスクの復元にはサーバーログインが必要です");
    }
    const db = getDb();
    const before = (
      await db.select().from(schema.tasks).where(eq(schema.tasks.id, taskId))
    )[0];
    if (!before) {
      throw new Error("復元対象のローカルタスクが見つかりません");
    }
    const opId = await enqueueOutbox({
      table: "tasks",
      action: "restore",
      entityId: taskId,
      ...authScopeOption(authScope),
      payload: deletionBatchId
        ? { deletion_batch_id: deletionBatchId }
        : {},
      baseUpdatedAt: before.updatedAt ?? null,
    });
    const wakeScope = await runForegroundSqliteWrite(() =>
      getOutboxMutationWakeScope(opId),
    );
    const rows = await db
      .select()
      .from(schema.tasks)
      .where(eq(schema.tasks.id, taskId));
    const local = rows[0] ? toApiShape(rows[0] as DbTask) : null;
    if (!local) throw new Error("復元されたタスクを取得できませんでした");
    notifyMutationQueued(wakeScope);
    // Keep the local tombstone until the explicit restore is acknowledged by
    // the server; a rejected/expired outbox operation must not look live.
    return local;
  },

  async reorder(projectId: string | null, taskIds: string[]): Promise<void> {
    const uniqueTaskIds = taskIds.filter(
      (taskId, index) => taskIds.indexOf(taskId) === index,
    );
    if (uniqueTaskIds.length === 0) return;

    const db = getDb();
    const token = await getToken();
    const hasToken = Boolean(token);
    const authScope = authScopeForToken(token);
    let shouldQueue = false;
    if (await canUseServerForTaskMutation(hasToken)) {
      try {
        if (projectId) {
          await taskApi.reorderTasks(projectId, uniqueTaskIds);
        } else {
          await taskApi.reorderAllTasks(uniqueTaskIds);
        }
        // The endpoint has committed the order.  A refresh failure is
        // ambiguous but must not enqueue a blind duplicate reorder.
        try {
          const refreshed = projectId
            ? await taskApi.listTasks(projectId)
            : await taskApi.listAllTasks();
          await applyRemoteTasks(refreshed);
        } catch {
          // Keep the optimistic local order; the next pull reconciles it.
        }
        return;
      } catch (error) {
        if (!shouldQueueTaskMutation(error)) throw error;
        shouldQueue = hasToken;
      }
    } else {
      shouldQueue = hasToken;
    }

    const optimisticNow = new Date().toISOString();
    for (const [index, taskId] of uniqueTaskIds.entries()) {
      await db
        .update(schema.tasks)
        .set({ sortOrder: index, updatedAt: optimisticNow })
        .where(and(eq(schema.tasks.id, taskId), isNull(schema.tasks.deletedAt)));
    }
    if (shouldQueue) {
      const opId = await enqueueOutbox({
        table: "tasks",
        action: "reorder",
        entityId: `reorder:${projectId ?? "all"}`,
        ...authScopeOption(authScope),
        payload: {
          project_id: projectId,
          task_ids: uniqueTaskIds,
        },
      });
      const wakeScope = await runForegroundSqliteWrite(() =>
        getOutboxMutationWakeScope(opId),
      );
      notifyMutationQueued(wakeScope);
    }
  },

  async delete(taskId: string): Promise<void> {
    const db = getDb();
    const token = await getToken();
    const hasToken = Boolean(token);
    const authScope = authScopeForToken(token);
    let shouldQueue = false;
    if (await canUseServerForTaskMutation(hasToken)) {
      try {
        await taskApi.deleteTask(taskId);
        // Keep the local tombstone in sync with the successful remote delete.
        shouldQueue = false;
      } catch (error) {
        if (!shouldQueueTaskMutation(error)) throw error;
        shouldQueue = hasToken;
      }
    } else {
      shouldQueue = hasToken;
    }

    const before = (
      await db.select().from(schema.tasks).where(eq(schema.tasks.id, taskId))
    )[0];
    const now = nowServerNaiveIso();
    await applyTaskTombstones([{ id: taskId, deleted_at: now }]);
    if (shouldQueue) {
      const opId = await enqueueOutbox({
        table: "tasks",
        action: "delete",
        entityId: taskId,
        ...authScopeOption(authScope),
        payload: {},
        baseUpdatedAt: before?.updatedAt ?? null,
      });
      const wakeScope = await runForegroundSqliteWrite(() =>
        getOutboxMutationWakeScope(opId),
      );
      notifyMutationQueued(wakeScope);
    }
    void rescheduleLocalTaskNotificationsFromCache();
  },
};
