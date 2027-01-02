/**
 * Docs Repository（アウトライン型ナレッジ）。
 *
 * 詳細設計書 2.4 / 2.5 / 2.7。Tasks の流儀（`applyRemote*` + `*Repo`）を踏襲するが、
 * Docs は派生更新（暗号化ミラー・検索index・エッジ・リビジョン・タスク連携）が
 * サーバ専用に集約されているため、**書き込みは online 直叩きせず常に
 * 「ローカル反映 + outbox 積み」**に一本化する（online でも次の runSync で push される）。
 *
 * サーバーの updated_at を serverUpdatedAt として保持し、未送信行は pull で
 * 上書きしない。競合時は outbox にサーバー値を保存して両方の編集を残す。
 */

import * as drizzleOrm from "drizzle-orm";
import { and, asc, count, eq, gt, inArray, isNull, like, or, sql } from "drizzle-orm";
import type { SQLiteBindParams } from "expo-sqlite";
import { getDb, getSqlite, schema } from "../db/client";
import {
  encodeDocsBoolean,
  encodeDocsJson,
  type DocsSqliteAsyncTransaction,
  type DocsSqliteProgress,
  withForegroundYieldingDocsExclusiveTransaction,
} from "../db/docs-sync-async";
import {
  runBackgroundSqliteWrite,
  runForegroundSqliteWrite,
} from "../db/sqlite-write-coordinator";
import {
  assertActiveWriter,
  type SqliteHandle,
  type SqliteWriter,
} from "../db/sqlite-writer";
import { compareDocsVersions } from "./docs-create-ack";
import {
  DOCS_MULTIROW_BATCH_SIZE,
  executeDocsMultiRowBatch,
  withDocsPreparedWrites,
} from "../db/docs-prepared-writes";
import { finalizeDocsSyncRunTx, tryFinalizeUnchangedDocsRunTx } from "./docs-sync-finalize";
import {
  getToken,
  getTokenAuthScope,
  getTokenSnapshot,
  readAuthActor,
  sha256Hex,
} from "../lib/auth";
import { getConfiguredApiServerFingerprint } from "../lib/api-client";
import { enqueueAuthScopeExclusive } from "../lib/auth-scope-queue";
import { resolveDocsCreateScope, resolveDocsParentCreateScope } from "./docs-create-scope";
import { matchesDocsStoredContent } from "./docs-create-ack";
import { canonicalizeIngestUrl, isSafeSourceRefUrl } from "../lib/clip-url";
import type {
  DocsEdge,
  DocsField,
  DocsFieldValue,
  DocsNode,
  DocsNodePlacement,
  DocsNodeSupertag,
  DocsSupertag,
  DocsSupertagField,
} from "../types/api";
import {
  enqueueOutbox,
  getOutboxMutationWakeScope,
  randomId,
  recordOutboxServerSnapshot,
  recordOutboxServerSnapshotInWriter,
  outboxMutationSnapshotCondition,
  type OutboxConflictReference,
  type OutboxConflictResolutionResult,
  validateOutboxConflictServerScope,
} from "./outbox";
import { notifyMutationQueued } from "../sync/task-mutation-wake";
import { compareDocsOutlineOrder } from "../lib/docs-sibling-order";
import {
  docsNodeDeletionIds,
  expandProtectedDocsNodeAncestors,
} from "./docs-reconciliation";
import {
  buildDocsAuthoritativeSets,
  forEachDocsPromotionChunk,
  loadDocsDirtyRowsForKeysTx,
  loadDocsDirtyRowsPagedTx,
  loadDocsMembershipSnapshotForKeysTx,
  loadDocsMembershipSnapshotTx,
  loadDocsPendingNodeCreatesTx,
  loadDocsQuarantineMembershipSnapshotTx,
  loadDocsQuarantineOutboxSnapshotTx,
  loadDocsScopedOutboxProtectionTx,
  type DocsPromotionKeysByTable,
} from "./docs-promotion-snapshot";
import {
  blankParagraphBodyJson,
  clearBlankParagraphMarker,
  isEditableDocsBlockBody,
  isExplicitBlankParagraph,
} from "../lib/docs-blank";
export {
  blankParagraphBodyJson,
  clearBlankParagraphMarker,
  isEditableDocsBlockBody,
  isExplicitBlankParagraph,
} from "../lib/docs-blank";

type DbNode = typeof schema.knowledgeNodes.$inferSelect;
type DbSupertag = typeof schema.knowledgeSupertags.$inferSelect;
type DbField = typeof schema.knowledgeFields.$inferSelect;
type DbFieldValue = typeof schema.knowledgeFieldValues.$inferSelect;

/** Identity captured when a UI draft first changes, before a delayed flush. */
export type DocsMutationGuard = {
  auth: Awaited<ReturnType<typeof getTokenSnapshot>>;
  workspaceId: string | null;
  projectId: string | null;
};

export type DocsCreateOptions = {
  /** Reserved by the editor; never replace this identity after native input mounts. */
  id?: string;
  guard?: DocsMutationGuard;
  afterId?: string;
  expectedParentId?: string | null;
};

export type DocsReadDegradedReason =
  | "workspace_projection_unavailable"
  | "membership_projection_unavailable"
  | "visibility_query_fallback"
  | "outbox_projection_unavailable"
  | "actor_scope_unavailable"
  | "diagnostic_aggregate_unavailable"
  | "auth_generation_mismatch"
  | "auth_generation_unknown"
  | "read_failed";

type DocsReadDiagnostics = {
  reasons: Set<DocsReadDegradedReason>;
};

type DocsReadGeneration = {
  auth: Awaited<ReturnType<typeof getTokenSnapshot>>;
  serverFingerprint: string;
  actorReadable: boolean;
  actor: { userId: string; serverFingerprint: string } | null;
};

class DocsReadCancelledError extends Error {
  constructor() {
    super("Docsのローカル読込が取消されました");
    this.name = "AbortError";
  }
}

function assertDocsReadActive(signal?: AbortSignal): void {
  if (signal?.aborted) throw new DocsReadCancelledError();
}

function isDocsReadCancelled(error: unknown): boolean {
  return error instanceof DocsReadCancelledError;
}

type DocsReadGenerationStatus = "stable" | "degraded" | "changed" | "unknown";

function markDocsReadDegraded(
  diagnostics: DocsReadDiagnostics | undefined,
  reason: DocsReadDegradedReason,
): void {
  diagnostics?.reasons.add(reason);
}

function blockedDocsReadSummary(
  reason: DocsReadDegradedReason,
): DocsPagesReadSummary {
  return {
    source: "local-cache",
    pages: [],
    visibleCount: 0,
    activeNodeCount: null,
    activeRootCount: null,
    localDirtyNodeCount: null,
    localDirtyRootCount: null,
    workspaceProjectionCount: null,
    outboxPendingCount: null,
    outboxFailedCount: null,
    actorScopeStatus: "error",
    aggregateStatus: "error",
    readStatus: "degraded",
    readDegradedReasons: [reason],
    generationStatus: "unknown",
  };
}

async function captureDocsReadGeneration(): Promise<DocsReadGeneration> {
  const [auth, serverFingerprint, actorRead] = await Promise.all([
    getTokenSnapshot(),
    getConfiguredApiServerFingerprint(),
    readAuthActor(),
  ]);
  return {
    auth,
    serverFingerprint,
    actorReadable: actorRead.readable,
    actor: actorRead.actor
      ? {
          userId: actorRead.actor.user_id,
          serverFingerprint: actorRead.actor.serverFingerprint,
        }
      : null,
  };
}

function compareDocsReadGeneration(
  start: DocsReadGeneration,
  end: DocsReadGeneration,
): DocsReadGenerationStatus {
  if (start.serverFingerprint !== end.serverFingerprint) return "changed";
  if (start.auth.token === end.auth.token && start.auth.revision === end.auth.revision) {
    return "stable";
  }
  const startScope = start.auth.token ? getTokenAuthScope(start.auth.token) : null;
  const endScope = end.auth.token ? getTokenAuthScope(end.auth.token) : null;
  const sameActor = startScope && endScope
    ? startScope === endScope
    : start.actor && end.actor
      ? start.actor.userId === end.actor.userId
        && start.actor.serverFingerprint === end.actor.serverFingerprint
      : !start.auth.token && !end.auth.token && !start.actor && !end.actor
        ? true
        : start.actorReadable && end.actorReadable
          ? false
          : null;
  if (sameActor === true) return "degraded";
  if (sameActor === false) return "changed";
  return "unknown";
}

/** Local read result used by the Docs list to distinguish an empty read from a failed read. */
export type DocsPagesReadSummary = {
  source: "local-cache";
  pages: DocsNode[];
  /** Exact listPages result count: visible root pages only. */
  visibleCount: number;
  /** Aggregate of active local node rows; these include non-root children. */
  activeNodeCount: number | null;
  activeRootCount: number | null;
  /** Dirty active local rows, without exposing titles or bodies. */
  localDirtyNodeCount: number | null;
  localDirtyRootCount: number | null;
  /** Current token's workspace projection; null means actor scope is unknown/error. */
  workspaceProjectionCount: number | null;
  /** Current token's Docs outbox; pending excludes terminal failed rows. */
  outboxPendingCount: number | null;
  outboxFailedCount: number | null;
  /** Token is resolved independently from a retained previous user identity. */
  actorScopeStatus: "resolved" | "unknown" | "error";
  aggregateStatus: "success" | "error";
  readStatus: "success" | "degraded";
  readDegradedReasons: DocsReadDegradedReason[];
  generationStatus: DocsReadGenerationStatus;
};

async function getSavedDocsWorkspaceIds(
  authScopeOverride?: string | null,
): Promise<string[]> {
  let authScope = authScopeOverride;
  if (authScopeOverride === undefined) {
    const token = await getToken();
    authScope = token ? getTokenAuthScope(token) : null;
  }
  if (!authScope) return [];
  const userId = authScope.slice("auth:".length);
  if (!userId) return [];
  const db = getDb();
  const rows = await db
    .select({ tableName: schema.syncState.tableName, cursor: schema.syncState.cursor })
    .from(schema.syncState)
    .where(like(schema.syncState.tableName, `docs_workspace:v2:${userId}%`));
  return rows
    .filter((row) => row.cursor)
    .map((row) => row.cursor as string);
}

/** Build an account/scope visibility predicate for local Docs reads. */
async function getDocsNodeVisibilityCondition(): Promise<unknown> {
  let workspaceIds: string[] = [];
  try {
    workspaceIds = await getSavedDocsWorkspaceIds();
  } catch {
    // A legacy/in-memory database may not have sync_state yet.  Fail closed
    // for clean rows rather than returning another account's cache.
    workspaceIds = [];
  }
  if (workspaceIds.length === 1) {
    return or(
      eq(schema.knowledgeNodes.workspaceId, workspaceIds[0]),
      eq(schema.knowledgeNodes.dirty, true),
    );
  }
  if (workspaceIds.length > 1) {
    return or(
      inArray(schema.knowledgeNodes.workspaceId, workspaceIds),
      eq(schema.knowledgeNodes.dirty, true),
    );
  }
  return eq(schema.knowledgeNodes.dirty, true);
}

type DocsVisibility = {
  membershipAvailable: boolean;
  entityKeys: Set<string>;
  dirtyEntityKeys: Set<string>;
  workspaceIds: string[];
};

/**
 * Relation rows are often created optimistically before the first validated
 * pull can persist a membership row.  Keep those rows visible to the current
 * account when their outbox operation is present, while still hiding clean
 * rows that only belong to a sibling scope.  `entityKeys` contains the
 * active/readonly server projection; `dirtyEntityKeys` is the conservative
 * local-edit projection loaded from this account's outbox.
 */
function docsRelationVisible(
  entityKey: string,
  visibility: DocsVisibility,
): boolean {
  return !visibility.membershipAvailable
    || visibility.entityKeys.has(entityKey)
    || visibility.dirtyEntityKeys.has(entityKey);
}

/**
 * Resolve the current account's active/readonly entity projection. SQL scope
 * and candidate predicates avoid materializing unrelated memberships. The
 * JS-side checks also remain for legacy SQLite/test doubles.
 */
async function getDocsVisibility(
  tableName: string,
  allowedScopeKeys?: ReadonlySet<string>,
  allowedEntityKeys?: ReadonlySet<string>,
  diagnostics?: DocsReadDiagnostics,
  context?: { workspaceIds: string[]; authScope: string | null },
): Promise<DocsVisibility> {
  let workspaceIds: string[] = context?.workspaceIds ?? [];
  try {
    if (!context) workspaceIds = await getSavedDocsWorkspaceIds();
  } catch {
    markDocsReadDegraded(diagnostics, "workspace_projection_unavailable");
    workspaceIds = [];
  }
  if (!schema.docsScopeMembership) {
    markDocsReadDegraded(diagnostics, "membership_projection_unavailable");
    return {
      membershipAvailable: false,
      entityKeys: new Set(),
      dirtyEntityKeys: new Set(),
      workspaceIds,
    };
  }
  let authScope: string | null = null;
  try {
    if (context) {
      authScope = context.authScope;
    } else {
      const token = await getToken();
      authScope = token && typeof getTokenAuthScope === "function"
        ? getTokenAuthScope(token)
        : null;
    }
    if (!authScope) {
      return {
        membershipAvailable: true,
        entityKeys: new Set(),
        dirtyEntityKeys: new Set(),
        workspaceIds,
      };
    }
    const db = getDb();
    const membership = schema.docsScopeMembership;
    const baseCondition = and(
      eq(membership.authScope, authScope),
      eq(membership.tableName, tableName),
      or(eq(membership.state, "active"), eq(membership.state, "readonly")),
    );
    const legacyQuery = () => db
      .select({ entityKey: membership.entityKey, scopeKey: membership.scopeKey })
      .from(membership)
      .where(baseCondition);
    let rows: Array<{ entityKey: string; scopeKey: string; isScopeWitness?: number }>;
    try {
      // Empty/unspecified scope sets keep the existing all-scope projection.
      // JSON binds keep both scope and candidate ID sets below SQLite's
      // variable limit, without splitting the read across snapshots.
      const scopeCondition = allowedScopeKeys?.size
        ? sql`${membership.scopeKey} IN (SELECT value FROM json_each(${JSON.stringify([...allowedScopeKeys])}))`
        : undefined;
      const scopedCondition = and(baseCondition, scopeCondition);
      if (allowedEntityKeys !== undefined) {
        // Scope witnesses preserve the dirty/legacy-NULL rules even when no
        // requested entity has membership. Both arms share one snapshot.
        const scopeWitnesses = allowedScopeKeys?.size
          ? sql`SELECT '' AS entityKey, scope_candidates.value AS scopeKey, 1 AS isScopeWitness
              FROM json_each(${JSON.stringify([...allowedScopeKeys])}) AS scope_candidates
              WHERE EXISTS (
                SELECT 1 FROM ${membership}
                WHERE ${baseCondition} AND ${membership.scopeKey} = scope_candidates.value
              )`
          : sql`SELECT '' AS entityKey, ${membership.scopeKey} AS scopeKey, 1 AS isScopeWitness
              FROM ${membership} WHERE ${baseCondition} GROUP BY ${membership.scopeKey}`;
        // CROSS JOIN keeps candidate IDs on the outside so SQLite can use the
        // existing auth/table/entity index even before ANALYZE has run.
        rows = await db.all<{ entityKey: string; scopeKey: string; isScopeWitness: number }>(sql`
          SELECT ${membership.entityKey} AS entityKey, ${membership.scopeKey} AS scopeKey, 0 AS isScopeWitness
          FROM json_each(${JSON.stringify([...allowedEntityKeys])}) AS candidate_ids
          CROSS JOIN ${membership}
          WHERE ${scopedCondition} AND ${membership.entityKey} = candidate_ids.value
          UNION ALL ${scopeWitnesses}
        `);
      } else {
        rows = await db
          .select({ entityKey: membership.entityKey, scopeKey: membership.scopeKey })
          .from(membership)
          .where(scopedCondition);
      }
    } catch {
      markDocsReadDegraded(diagnostics, "visibility_query_fallback");
      // A root-list read is deliberately bounded to the candidate entity IDs.
      // Falling back to an unbounded membership scan would put the original
      // 100k+ row JS-thread stall back on the first-paint path. Fail closed;
      // the cached title snapshot remains displayable while the next read or
      // sync retries the projection.
      if (allowedEntityKeys === undefined) {
        rows = await legacyQuery();
      } else if (allowedEntityKeys.size === 0) {
        rows = [];
      } else {
        // ORM fallback remains SQL-filtered by the bounded root candidate
        // list. Chunk below SQLite's bind parameter ceiling.
        rows = [];
        const candidateIds = [...allowedEntityKeys];
        for (let offset = 0; offset < candidateIds.length; offset += 400) {
          const chunk = candidateIds.slice(offset, offset + 400);
          const candidateRows = await db
            .select({ entityKey: membership.entityKey, scopeKey: membership.scopeKey })
            .from(membership)
            .where(and(baseCondition, inArray(membership.entityKey, chunk)));
          rows.push(...candidateRows);
        }
        if (allowedScopeKeys?.size) {
          rows.push(...[...allowedScopeKeys].map((scopeKey) => ({
            entityKey: "",
            scopeKey,
            isScopeWitness: 1,
          })));
        }
      }
    }
    const activeScopeKeys = new Set(
      rows
        .map((row) => row.scopeKey)
        .filter((scopeKey): scopeKey is string => typeof scopeKey === "string" && scopeKey.length > 0),
    );
    const entityRows = rows.filter((row) => row.isScopeWitness !== 1);
    const visibleRows = allowedScopeKeys?.size
      ? entityRows.filter((row) =>
          typeof row.scopeKey === "string" && allowedScopeKeys.has(row.scopeKey),
        )
      : entityRows;
    const visibleScopeKeys = allowedScopeKeys?.size
      ? new Set(
          [...activeScopeKeys].filter((scopeKey) => allowedScopeKeys.has(scopeKey)),
        )
      : activeScopeKeys;
    let dirtyEntityKeys = new Set<string>();
    try {
      let dirtyRows = allowedEntityKeys !== undefined
        ? allowedEntityKeys.size === 0
          ? []
          : await db.all<{
              entityId: string;
              docsScopeKey: string | null;
              blockedReason: string | null;
            }>(sql`
              SELECT outbox.entity_id AS entityId,
                     outbox.docs_scope_key AS docsScopeKey,
                     outbox.blocked_reason AS blockedReason
                FROM outbox
                JOIN json_each(${JSON.stringify([...allowedEntityKeys])}) AS candidate_ids
                  ON outbox.entity_id = candidate_ids.value
               WHERE outbox.auth_scope = ${authScope}
                 AND outbox.table_name = ${tableName}
            `)
        : await db
          .select({
            entityId: schema.outbox.entityId,
            docsScopeKey: schema.outbox.docsScopeKey,
            blockedReason: schema.outbox.blockedReason,
          })
          .from(schema.outbox)
          .where(
            and(
              eq(schema.outbox.authScope, authScope),
              eq(schema.outbox.tableName, tableName),
            ),
          );
      // A pending edit protects a relation only when its composite scope is
      // one of the account's active/readonly projections.  Legacy NULL scope
      // rows are intentionally fail-closed here; migration/backfill can
      // resolve them, while an ambiguous sibling UUID must not become visible
      // merely because it has an outbox entry.
      dirtyEntityKeys = new Set(
        dirtyRows
          .filter((row) =>
            row.blockedReason == null
            && (
              (typeof row.docsScopeKey === "string" && visibleScopeKeys.has(row.docsScopeKey))
              // Legacy test/upgrade projections may expose membership without
              // a scope_key yet.  Only retain their NULL-key edits while no
              // active composite scope is known; migration blocks ambiguous
              // rows once the new scope metadata is available.
              || (row.docsScopeKey == null && visibleScopeKeys.size === 0)
            ),
          )
          .map((row) => row.entityId),
      );
    } catch {
      if (allowedEntityKeys !== undefined && allowedEntityKeys.size > 0) {
        // Candidate fallback is bounded and never scans the whole outbox.
        const candidateIds = [...allowedEntityKeys];
        const boundedRows: Array<{
          entityId: string;
          docsScopeKey: string | null;
          blockedReason: string | null;
        }> = [];
        for (let offset = 0; offset < candidateIds.length; offset += 400) {
          const chunk = candidateIds.slice(offset, offset + 400);
          boundedRows.push(...await db
            .select({
              entityId: schema.outbox.entityId,
              docsScopeKey: schema.outbox.docsScopeKey,
              blockedReason: schema.outbox.blockedReason,
            })
            .from(schema.outbox)
            .where(and(
              eq(schema.outbox.authScope, authScope),
              eq(schema.outbox.tableName, tableName),
              inArray(schema.outbox.entityId, chunk),
            )));
        }
        dirtyEntityKeys = new Set(boundedRows
          .filter((row) => row.blockedReason == null && (
            (typeof row.docsScopeKey === "string" && visibleScopeKeys.has(row.docsScopeKey))
            || (row.docsScopeKey == null && visibleScopeKeys.size === 0)
          ))
          .map((row) => row.entityId));
      }
      // Older schemas may have auth_scope/outbox projection absent; retain
      // only null-workspace dirty rows in docsRowVisible below.
      markDocsReadDegraded(diagnostics, "outbox_projection_unavailable");
    }
    return {
      membershipAvailable: true,
      entityKeys: new Set(visibleRows.map((row) => row.entityKey)),
      dirtyEntityKeys,
      workspaceIds,
    };
  } catch {
    // A rolling upgrade may expose the Drizzle symbol before the table exists.
    markDocsReadDegraded(diagnostics, "membership_projection_unavailable");
    return {
      membershipAvailable: false,
      entityKeys: new Set(),
      dirtyEntityKeys: new Set(),
      workspaceIds,
    };
  }
}

function docsRowVisible(
  row: { id?: string | null; workspaceId?: string | null; dirty?: boolean | null },
  visibility: DocsVisibility,
): boolean {
  const entityKey = row.id == null ? null : String(row.id);
  if (visibility.membershipAvailable) {
    // Dirty rows with no server workspace are local edits created in the
    // current account; clean rows require an active/readonly membership.
    return Boolean(
      (entityKey && visibility.entityKeys.has(entityKey))
      || (
        row.dirty === true
        && Boolean(entityKey && visibility.dirtyEntityKeys.has(entityKey))
      )
      || (row.dirty === true && !row.workspaceId),
    );
  }
  if (visibility.workspaceIds.length) {
    return Boolean(
      (row.workspaceId && visibility.workspaceIds.includes(row.workspaceId))
      || row.dirty === true,
    );
  }
  return row.dirty === true;
}

/**
 * Resolve the composite scope(s) for a node-centric read.  A live row carries
 * its canonical library/project identity; membership is the fallback for an
 * optimistic local row whose workspace has not been assigned yet.
 */
async function getDocsNodeScopeKeys(
  nodeId: string,
  row?: DbNode | null,
): Promise<Set<string> | undefined> {
  const resolvedRow = row === undefined ? await getNodeRow(nodeId) : row;
  const directScope = resolvedRow && Object.prototype.hasOwnProperty.call(resolvedRow, "projectId")
    ? docsScopeKeyForRow(resolvedRow)
    : null;
  if (directScope) return new Set([directScope]);
  if (!schema.docsScopeMembership) return undefined;
  try {
    const token = await getToken();
    const authScope = token ? getTokenAuthScope(token) : null;
    if (!authScope) return undefined;
    const db = getDb();
    const rows = await db
      .select({ scopeKey: schema.docsScopeMembership.scopeKey })
      .from(schema.docsScopeMembership)
      .where(and(
        eq(schema.docsScopeMembership.authScope, authScope),
        eq(schema.docsScopeMembership.tableName, "knowledge_nodes"),
        eq(schema.docsScopeMembership.entityKey, nodeId),
        or(
          eq(schema.docsScopeMembership.state, "active"),
          eq(schema.docsScopeMembership.state, "readonly"),
        ),
      ));
    const keys = new Set(
      rows
        .map((entry) => entry.scopeKey)
        .filter((scopeKey): scopeKey is string => typeof scopeKey === "string" && scopeKey.length > 0),
    );
    return keys.size ? keys : undefined;
  } catch {
    return undefined;
  }
}

// openDatabaseSync 上では drizzle の await は実質同期実行になるため、数万行の
// apply を 1 マイクロタスクで回すと JS スレッドを数十秒占有する。200 行ごとに
// イベントループへ yield して UI をブロックしない。
// テストからチャンク境界の挙動を検証できるよう公開する（本番値は 200）。
export const DOCS_APPLY_CHUNK_SIZE = 200;

type DocsPreservationSets = {
  /** outbox に pending がある entityId 集合（未送信の編集を pull で潰さない）。 */
  outbox: Set<string>;
  /** dirty=true のローカル行 id 集合（entityId 形式は複合キーで "a:b"）。 */
  dirty: Set<string>;
};

/**
 * table 単位で「pull 上書きから守るべき行」を 2 クエリで一括ロードする（同期）。
 * 旧 `hasPendingOutbox` + `localDocsRowIsDirty` の行ごと N+1 を置き換える。
 * 判定意味・複合キーの entityId 形式（"nodeId:fieldId" 等）は従来と同一。
 */
function readDocsPreservationSets(
  db: SqliteHandle,
  table: string,
  authScope: string | null,
  requestedScopeKey?: string | null,
  requestedNodeIds?: readonly string[],
): DocsPreservationSets {
  // A small node read-through (including a new local outline row) only
  // compares these IDs. Keep bulk/relation callers on their existing path.
  const nodeIds = table === "knowledge_nodes" ? requestedNodeIds : undefined;
  const outboxRows = db
    .select({
      entityId: schema.outbox.entityId,
      authScope: schema.outbox.authScope,
      docsScopeKey: schema.outbox.docsScopeKey,
    })
    .from(schema.outbox)
    // Filter the account in JavaScript after selecting the legacy nullable
    // auth_scope column.  Besides preserving pre-auth rows safely, this keeps
    // old in-memory test doubles (which only understand tableName=) honest.
    .where(nodeIds
      ? and(eq(schema.outbox.tableName, table), inArray(schema.outbox.entityId, [...nodeIds]))
      : eq(schema.outbox.tableName, table))
    .all();
  const outbox = new Set(
    outboxRows
      .filter((row) =>
        (authScope
          ? row.authScope == null || row.authScope === authScope
          : row.authScope == null)
        && (
          !requestedScopeKey
          || !table.startsWith("knowledge_")
          || row.docsScopeKey === requestedScopeKey
        ),
      )
      .map((row) => row.entityId),
  );

  const dirty = new Set<string>();
  if (table === "knowledge_nodes") {
    const rows = db
      .select({ id: schema.knowledgeNodes.id })
      .from(schema.knowledgeNodes)
      .where(nodeIds
        ? and(eq(schema.knowledgeNodes.dirty, true), inArray(schema.knowledgeNodes.id, [...nodeIds]))
        : eq(schema.knowledgeNodes.dirty, true))
      .all();
    for (const row of rows) dirty.add(row.id);
  } else if (table === "knowledge_supertags") {
    const rows = db
      .select({ id: schema.knowledgeSupertags.id })
      .from(schema.knowledgeSupertags)
      .where(eq(schema.knowledgeSupertags.dirty, true))
      .all();
    for (const row of rows) dirty.add(row.id);
  } else if (table === "knowledge_node_supertags") {
    const rows = db
      .select({
        nodeId: schema.knowledgeNodeSupertags.nodeId,
        supertagId: schema.knowledgeNodeSupertags.supertagId,
      })
      .from(schema.knowledgeNodeSupertags)
      .where(eq(schema.knowledgeNodeSupertags.dirty, true))
      .all();
    for (const row of rows) dirty.add(`${row.nodeId}:${row.supertagId}`);
  } else if (table === "knowledge_field_values") {
    const rows = db
      .select({
        nodeId: schema.knowledgeFieldValues.nodeId,
        fieldId: schema.knowledgeFieldValues.fieldId,
      })
      .from(schema.knowledgeFieldValues)
      .where(eq(schema.knowledgeFieldValues.dirty, true))
      .all();
    for (const row of rows) dirty.add(`${row.nodeId}:${row.fieldId}`);
  }
  return { outbox, dirty };
}

/** token 読取を伴う非同期形。writer外の read-through / 互換経路が使う。 */
async function loadDocsPreservationSets(
  table: string,
  requestedAuthScope?: string,
  requestedScopeKey?: string | null,
  requestedNodeIds?: readonly string[],
): Promise<DocsPreservationSets> {
  let authScope: string | null = requestedAuthScope ?? null;
  if (requestedAuthScope === undefined) {
    authScope = await resolveDocsPreservationAuthScope();
  }
  return readDocsPreservationSets(
    getDb(),
    table,
    authScope,
    requestedScopeKey,
    requestedNodeIds,
  );
}

function loadDocsPreservationSetsInWriter(
  w: SqliteWriter,
  tx: SqliteHandle,
  table: string,
  authScope: string | null,
  requestedScopeKey?: string | null,
  requestedNodeIds?: readonly string[],
): DocsPreservationSets {
  assertActiveWriter(w);
  return readDocsPreservationSets(tx, table, authScope, requestedScopeKey, requestedNodeIds);
}

/**
 * 事前ロードした Set で「この行を pull 上書きから守るか」を判定する。
 * 旧 `shouldPreserveRemoteDocsRow` と同じく outbox → dirty の順で優先し、
 * 守る場合はサーバ版 snapshot を従来同様に記録する。
 */
async function preserveDocsRow(
  sets: DocsPreservationSets,
  table: string,
  entityId: string,
  serverPayload: unknown,
): Promise<boolean> {
  if (sets.outbox.has(entityId)) {
    await recordOutboxServerSnapshot(table, entityId, serverPayload);
    return true;
  }
  if (sets.dirty.has(entityId)) {
    writeLocalDocsServerSnapshot(getDb(), table, entityId, serverPayload);
    return true;
  }
  return false;
}

function preserveDocsRowInWriter(
  w: SqliteWriter,
  tx: SqliteHandle,
  sets: DocsPreservationSets,
  authScope: string | null,
  table: string,
  entityId: string,
  serverPayload: unknown,
): boolean {
  assertActiveWriter(w);
  if (sets.outbox.has(entityId)) {
    recordOutboxServerSnapshotInWriter(w, tx, authScope, table, entityId, serverPayload);
    return true;
  }
  if (sets.dirty.has(entityId)) {
    writeLocalDocsServerSnapshot(tx, table, entityId, serverPayload);
    return true;
  }
  return false;
}

function saveLocalDocsServerSnapshotInWriter(
  w: SqliteWriter,
  tx: SqliteHandle,
  table: string,
  entityId: string,
  payload: unknown,
): void {
  assertActiveWriter(w);
  writeLocalDocsServerSnapshot(tx, table, entityId, payload);
}

function writeLocalDocsServerSnapshot(
  db: SqliteHandle,
  table: string,
  entityId: string,
  payload: unknown,
): void {
  const conflictPayload = payload as never;
  if (table === "knowledge_nodes") {
    db.update(schema.knowledgeNodes)
      .set({ conflictPayload })
      .where(eq(schema.knowledgeNodes.id, entityId))
      .run();
    return;
  }
  if (table === "knowledge_supertags") {
    db.update(schema.knowledgeSupertags)
      .set({ conflictPayload })
      .where(eq(schema.knowledgeSupertags.id, entityId))
      .run();
    return;
  }
  const [first, second] = entityId.split(":", 2);
  if (!first || !second) return;
  if (table === "knowledge_node_supertags") {
    db.update(schema.knowledgeNodeSupertags)
      .set({ conflictPayload })
      .where(
        and(
          eq(schema.knowledgeNodeSupertags.nodeId, first),
          eq(schema.knowledgeNodeSupertags.supertagId, second),
        ),
      )
      .run();
    return;
  }
  if (table === "knowledge_field_values") {
    db.update(schema.knowledgeFieldValues)
      .set({ conflictPayload })
      .where(
        and(
          eq(schema.knowledgeFieldValues.nodeId, first),
          eq(schema.knowledgeFieldValues.fieldId, second),
        ),
      )
      .run();
  }
}

// ---------- 行 → API 形マッパ ----------

function toNode(row: DbNode): DocsNode {
  const bodyJson = (row.bodyJson as Record<string, unknown> | null) ?? null;
  const nodeType = (row.nodeType as DocsNode["node_type"]) ?? "node";
  const systemKey = typeof row.systemKey === "string" ? row.systemKey.trim() : "";
  const explicitBlank = !systemKey
    && isExplicitBlankParagraph(row.title, bodyJson, nodeType);
  return {
    id: row.id,
    workspace_id: row.workspaceId ?? null,
    parent_id: row.parentId ?? null,
    root_page_id: row.rootPageId ?? null,
    project_id: row.projectId ?? null,
    source: row.source ?? null,
    access: row.access ?? null,
    read_only: Boolean(row.readOnly),
    system_key: row.systemKey ?? null,
    title: row.title,
    aliases: Array.isArray(row.aliases) ? (row.aliases as string[]) : [],
    description: row.description ?? null,
    body_json: bodyJson,
    body_text: explicitBlank ? "" : row.bodyText ?? null,
    node_type: nodeType,
    // The local schema intentionally stores the marker in body_json (the
    // server's ``is_explicit_blank`` column is a server-owned projection).
    // Expose the same discriminator to mobile callers without adding another
    // SQLite migration or risking stale duplicate state.
    is_explicit_blank: explicitBlank,
    display_props: (row.displayProps as Record<string, unknown> | null) ?? null,
    query_json: (row.queryJson as Record<string, unknown> | null) ?? null,
    view_json: (row.viewJson as Record<string, unknown> | null) ?? null,
    day_date: row.dayDate ?? null,
    sort_order: row.sortOrder ?? null,
    created_by: row.createdBy ?? null,
    updated_by: row.updatedBy ?? null,
    created_at: row.createdAt ?? null,
    updated_at: row.updatedAt ?? null,
    archived_at: row.archivedAt ?? null,
  };
}

type DocsRootListRow = Pick<
  DbNode,
  | "id" | "workspaceId" | "parentId" | "rootPageId" | "projectId"
  | "source" | "access" | "readOnly" | "systemKey" | "title"
  | "description" | "nodeType" | "sortOrder" | "dirty"
  | "createdBy" | "updatedBy" | "createdAt" | "updatedAt" | "archivedAt"
>;

/**
 * The Docs root list needs identity, title and ordering metadata only. Never
 * select body_json/body_text while building the first-paint list projection.
 */
function toDocsRootListNode(row: DocsRootListRow): DocsNode {
  return {
    id: row.id,
    workspace_id: row.workspaceId ?? null,
    parent_id: row.parentId ?? null,
    root_page_id: row.rootPageId ?? null,
    project_id: row.projectId ?? null,
    source: row.source ?? null,
    access: row.access ?? null,
    read_only: Boolean(row.readOnly),
    system_key: row.systemKey ?? null,
    is_explicit_blank: false,
    canonical_title: null,
    lifecycle: null,
    title: row.title,
    aliases: [],
    description: row.description ?? null,
    body_json: null,
    body_text: null,
    node_type: (row.nodeType as DocsNode["node_type"]) ?? "node",
    display_props: null,
    query_json: null,
    view_json: null,
    day_date: null,
    sort_order: row.sortOrder ?? null,
    created_by: row.createdBy ?? null,
    updated_by: row.updatedBy ?? null,
    created_at: row.createdAt ?? null,
    updated_at: row.updatedAt ?? null,
    archived_at: row.archivedAt ?? null,
  };
}

function toSupertag(row: DbSupertag): DocsSupertag {
  return {
    id: row.id,
    workspace_id: row.workspaceId ?? null,
    parent_supertag_id: row.parentSupertagId ?? null,
    system_key: row.systemKey ?? null,
    definition_role: row.definitionRole as DocsSupertag["definition_role"],
    name: row.name,
    base_type: row.baseType ?? null,
    description: row.description ?? null,
    icon: row.icon ?? null,
    color: row.color ?? null,
    template_json: (row.templateJson as Record<string, unknown> | null) ?? null,
    pinned_field_ids: Array.isArray(row.pinnedFieldIds)
      ? (row.pinnedFieldIds as string[])
      : [],
    config_json: (row.configJson as Record<string, unknown> | null) ?? null,
    title_template: row.titleTemplate ?? null,
    ai_instructions: row.aiInstructions ?? null,
    created_at: row.createdAt ?? null,
    updated_at: row.updatedAt ?? null,
  };
}

function toField(row: DbField): DocsField {
  return {
    id: row.id,
    workspace_id: row.workspaceId ?? null,
    supertag_id: row.supertagId ?? null,
    system_key: row.systemKey ?? null,
    name: row.name,
    field_type: (row.fieldType as DocsField["field_type"]) ?? "text",
    required: Boolean(row.required),
    options_json: (row.optionsJson as Record<string, unknown> | null) ?? null,
    default_value_json: row.defaultValueJson ?? null,
    sort_order: row.sortOrder ?? null,
    created_at: row.createdAt ?? null,
    updated_at: row.updatedAt ?? null,
  };
}

function toFieldValue(row: DbFieldValue): DocsFieldValue {
  return {
    node_id: row.nodeId,
    field_id: row.fieldId,
    value_json: row.valueJson ?? null,
    value_text: row.valueText ?? null,
    value_number: row.valueNumber ?? null,
    value_datetime: row.valueDatetime ?? null,
    target_node_id: row.targetNodeId ?? null,
    updated_at: row.updatedAt ?? null,
    updated_by: row.updatedBy ?? null,
  };
}

// ---------- applyRemote 群（pull / push 応答の反映） ----------

function remoteDocsNodeValues(n: DocsNode, now: string) {
  const rawTitle = n.title ?? "";
  const systemKey = typeof n.system_key === "string" ? n.system_key.trim() : "";
  const canonicalTitle = typeof n.canonical_title === "string"
    && n.canonical_title.trim().length > 0
    && systemKey.startsWith("project_information:")
    ? n.canonical_title.trim()
    : null;
  const title = canonicalTitle ?? rawTitle;
  const nodeType = n.node_type ?? "node";
  const serverBlankDiscriminatorKnown = typeof n.is_explicit_blank === "boolean";
  const explicitBlank = !systemKey
    && title === ""
    && nodeType === "node"
    && (serverBlankDiscriminatorKnown
      ? n.is_explicit_blank === true
      : isExplicitBlankParagraph(title, n.body_json, nodeType));
  const bodyJson = explicitBlank
    ? blankParagraphBodyJson(n.body_json)
    : serverBlankDiscriminatorKnown && title === ""
      ? clearBlankParagraphMarker(n.body_json)
      : (n.body_json as unknown) ?? null;
  return {
    id: n.id,
    workspaceId: n.workspace_id ?? null,
    parentId: n.parent_id ?? null,
    rootPageId: n.root_page_id ?? null,
    projectId: n.project_id ?? null,
    source: n.source ?? null,
    access: n.access ?? null,
    readOnly: n.read_only ?? n.access === "read",
    systemKey: n.system_key ?? null,
    title,
    aliases: (n.aliases as unknown) ?? [],
    description: n.description ?? null,
    bodyJson,
    bodyText: explicitBlank ? "" : canonicalTitle ?? n.body_text ?? null,
    nodeType,
    displayProps: (n.display_props as unknown) ?? null,
    queryJson: (n.query_json as unknown) ?? null,
    viewJson: (n.view_json as unknown) ?? null,
    dayDate: n.day_date ?? null,
    sortOrder: n.sort_order ?? null,
    createdBy: n.created_by ?? null,
    updatedBy: n.updated_by ?? null,
    createdAt: n.created_at ?? now,
    updatedAt: n.updated_at ?? now,
    serverUpdatedAt: n.updated_at ?? now,
    dirty: false,
    conflictPayload: null,
    archivedAt: n.archived_at ?? null,
  };
}

function remoteDocsNodeUpdateSet(
  values: ReturnType<typeof remoteDocsNodeValues>,
  canonicalCreatedAt?: string | null,
) {
  return {
    workspaceId: values.workspaceId,
    parentId: values.parentId,
    rootPageId: values.rootPageId,
    projectId: values.projectId,
    source: values.source,
    access: values.access,
    readOnly: values.readOnly,
    systemKey: values.systemKey,
    title: values.title,
    aliases: values.aliases,
    description: values.description,
    bodyJson: values.bodyJson,
    bodyText: values.bodyText,
    nodeType: values.nodeType,
    displayProps: values.displayProps,
    queryJson: values.queryJson,
    viewJson: values.viewJson,
    dayDate: values.dayDate,
    sortOrder: values.sortOrder,
    // Complete the creator on an optimistic local INSERT when its canonical
    // receipt arrives. Omitted creator metadata must not erase known authors.
    ...(values.createdBy !== null ? { createdBy: values.createdBy } : {}),
    ...(typeof canonicalCreatedAt === "string" ? { createdAt: canonicalCreatedAt } : {}),
    updatedBy: values.updatedBy,
    updatedAt: values.updatedAt,
    serverUpdatedAt: values.serverUpdatedAt,
    dirty: values.dirty,
    conflictPayload: values.conflictPayload,
    archivedAt: values.archivedAt,
  };
}

/**
 * Synchronous node projection. `force` skips preservation (the caller has
 * already discarded the Docs outbox/cache); otherwise `authScope` is the
 * account resolved by the caller's prepare step.
 */
export function applyRemoteDocsNodesInWriter(
  w: SqliteWriter,
  tx: SqliteHandle,
  rows: DocsNode[],
  authScope: string | null,
  options: { force?: boolean } = {},
): void {
  assertActiveWriter(w);
  if (!rows.length) return;
  const now = new Date().toISOString();
  const sets = options.force
    ? null
    : loadDocsPreservationSetsInWriter(
        w,
        tx,
        "knowledge_nodes",
        authScope,
        undefined,
        rows.length <= DOCS_APPLY_CHUNK_SIZE ? rows.map((node) => node.id) : undefined,
      );
  for (const n of rows) {
    if (
      sets
      && preserveDocsRowInWriter(w, tx, sets, authScope, "knowledge_nodes", n.id, n)
    ) {
      continue;
    }
    const values = remoteDocsNodeValues(n, now);
    if (n.read_only === true || n.access === "read") advanceDocsPermissionReadEpoch();
    tx.insert(schema.knowledgeNodes)
      .values(values)
      .onConflictDoUpdate({
        target: schema.knowledgeNodes.id,
        set: remoteDocsNodeUpdateSet(values, n.created_at),
      })
      .run();
    if (n.read_only === true || n.access === "read") advanceDocsPermissionReadEpoch();
  }
}

/**
 * Direct canonical reads share the same SQLite writer as foreground edits:
 * serialize the small read-through mirror write so a concurrent exclusive
 * promotion cannot turn an authorized HTTP 200 into a local "not found".
 * 強制再同期（force）は background、直接読取のミラー書込みは foreground。
 * どちらも DOCS_APPLY_CHUNK_SIZE 行ごとの独立 transaction で適用し、
 * 37万件規模でも JS thread へ定期的に制御を返す。
 */
export async function applyRemoteDocsNodes(
  rows: DocsNode[],
  options: { force?: boolean } = {},
): Promise<void> {
  if (!rows.length) return;
  const authScope = options.force ? null : await resolveDocsPreservationAuthScope();
  await runDocsApplyChunks(
    rows,
    options.force ? runBackgroundSqliteWrite : runForegroundSqliteWrite,
    (w, tx, chunk) => applyRemoteDocsNodesInWriter(w, tx, chunk, authScope, options),
  );
}

export type DocsRootBootstrapScope = {
  workspace_id: string;
  project_id?: string | null;
  source?: string;
  access?: string;
  read_only?: boolean;
};

/**
 * Make authorized root rows from a validated first Docs page locally visible
 * before the rest of a staged snapshot completes. This only upserts root
 * candidates and their scope membership; it never reconciles IDs, removes
 * live rows, touches outbox, or advances a digest/last-pulled watermark.
 */
export async function applyRemoteDocsRootBootstrapRows(
  rows: readonly DocsNode[],
  authScope: string,
  scopes: readonly DocsRootBootstrapScope[],
  options: { applyNodes: boolean; workspaceStateKey: string; assertActive?: () => void },
): Promise<{ workspaceId: string; projectId: string | null; rowCount: number } | null> {
  if (!schema.docsScopeMembership || !options.workspaceStateKey) return null;
  const rootRows = rows.filter((row) =>
    row.node_type === "node"
    && row.parent_id == null
    && row.archived_at == null
    && typeof row.workspace_id === "string"
    && row.workspace_id.length > 0,
  );
  if (!rootRows.length) return null;
  const scopeMeta = scopes.find((scope) =>
    ["owner", "write", "read"].includes(scope.access ?? "")
    && rootRows.some((row) =>
      row.workspace_id === scope.workspace_id
      && (row.project_id ?? null) === (scope.project_id ?? null),
    ),
  );
  if (!scopeMeta) return null;
  const workspaceId = scopeMeta.workspace_id;
  const projectId = scopeMeta.project_id ?? null;
  const scopedRoots = rootRows.filter((row) =>
    row.workspace_id === workspaceId && (row.project_id ?? null) === projectId,
  );
  if (!scopedRoots.length) return null;
  const scopeKey = docsScopeKeyFromEntry(scopeMeta);
  const now = new Date().toISOString();

  await runBackgroundSqliteWrite((writer) => {
    options.assertActive?.();
    getDb().transaction((tx) => {
      options.assertActive?.();
      if (options.applyNodes) {
        applyRemoteDocsNodesInWriter(writer, tx, scopedRoots, authScope);
      }
      for (const row of scopedRoots) {
        const readOnly = row.read_only === true
          || row.access === "read"
          || scopeMeta.read_only === true
          || scopeMeta.access === "read";
        const state = readOnly ? "readonly" : "active";
        tx.insert(schema.docsScopeMembership)
          .values({
            authScope,
            scopeKey,
            scopeId: workspaceId,
            projectId,
            tableName: "knowledge_nodes",
            entityKey: row.id,
            state,
            access: readOnly ? "read" : row.access ?? scopeMeta.access ?? null,
            readOnly,
            updatedAt: now,
          })
          .onConflictDoUpdate({
            target: [
              schema.docsScopeMembership.authScope,
              schema.docsScopeMembership.scopeKey,
              schema.docsScopeMembership.tableName,
              schema.docsScopeMembership.entityKey,
            ],
            set: {
              scopeId: workspaceId,
              projectId,
              state,
              access: readOnly ? "read" : row.access ?? scopeMeta.access ?? null,
              readOnly,
              updatedAt: now,
            },
          })
          .run();
      }
      // Make just this authorized root projection readable while the rest of
      // the staged snapshot continues. The final promotion still owns all
      // digests, cursors, tombstones and authoritative-ID reconciliation.
      tx.insert(schema.syncState)
        .values({
          tableName: options.workspaceStateKey,
          lastPulledAt: null,
          lastPushedAt: null,
          cursor: workspaceId,
        })
        .onConflictDoUpdate({
          target: schema.syncState.tableName,
          set: { cursor: workspaceId },
        })
        .run();
    });
    options.assertActive?.();
  });
  return { workspaceId, projectId, rowCount: scopedRoots.length };
}

/**
 * Serialize a canonical Docs read-through and its related projections with
 * auth transitions.  The callback receives the private writer so a
 * read-through invoked inside this boundary does not enqueue the same auth
 * tail again.  Independent callers of the public read-through below still
 * take the queue normally.
 */
let docsPermissionEpoch = 0;
// Server-authorized media reads do not depend on intermediate SQLite bootstrap writes.
let docsCanonicalReadEpoch = 0;
const docsPermissionListeners = new Set<() => void>();
export function getDocsPermissionReadEpoch(): number { return docsPermissionEpoch; }
export function getDocsCanonicalReadEpoch(): number { return docsCanonicalReadEpoch; }
export function subscribeDocsPermissionReadEpoch(listener: () => void): () => void {
  docsPermissionListeners.add(listener);
  return () => { docsPermissionListeners.delete(listener); };
}
function advanceDocsPermissionReadEpoch(canonicalChanged = true): void {
  docsPermissionEpoch += 1;
  if (canonicalChanged) docsCanonicalReadEpoch += 1;
  for (const listener of docsPermissionListeners) listener();
}

export function runDocsAuthProjection<T>(
  operation: (
    applyNode: (
      node: DocsNode,
      options?: { permissionEpoch?: number; assertCurrent?: () => void },
    ) => Promise<{ membershipApplied: boolean; access?: string; readOnly?: boolean }>,
  ) => Promise<T>,
): Promise<T> {
  return enqueueAuthScopeExclusive(() =>
    operation((node, options) => applyRemoteDocsNodeReadThroughInternal(node, options)),
  );
}

/**
 * Apply one ACL-checked canonical node read-through and, when an already
 * active/readonly scope projection proves the account's access, materialize
 * the matching node membership.  A missing scope projection stays fail-closed
 * and is reported to the caller instead of granting a new local scope.
 */
async function applyRemoteDocsNodeReadThroughInternal(
  node: DocsNode,
  options: { permissionEpoch?: number; assertCurrent?: () => void } = {},
): Promise<{ membershipApplied: boolean; access?: string; readOnly?: boolean }> {
  let membershipApplied = false;
  let effectiveAccess: string | undefined;
  let effectiveReadOnly: boolean | undefined;
  const expectedToken = await getTokenSnapshot();
  await runForegroundSqliteWrite(async (writer) => {
    options.assertCurrent?.();
    const queuedToken = await getTokenSnapshot();
    if (
      queuedToken.revision !== expectedToken.revision
      || queuedToken.token !== expectedToken.token
    ) {
      return;
    }
    const authScope = queuedToken.token ? getTokenAuthScope(queuedToken.token) : null;
    const scopeId = node.workspace_id;
    const scopeKey = scopeId
      ? `${scopeId}|project:${node.project_id ?? ""}`
      : null;
    const db = getDb();
    const preservation = await loadDocsPreservationSets(
      "knowledge_nodes",
      authScope ?? undefined,
      scopeKey,
    );
    const protectedRow = preservation.outbox.has(node.id) || preservation.dirty.has(node.id);
    if (protectedRow) {
      await preserveDocsRow(preservation, "knowledge_nodes", node.id, node);
    }
    const existingRows = await db
      .select({
        workspaceId: schema.knowledgeNodes.workspaceId,
        projectId: schema.knowledgeNodes.projectId,
        updatedAt: schema.knowledgeNodes.updatedAt,
        serverUpdatedAt: schema.knowledgeNodes.serverUpdatedAt,
        archivedAt: schema.knowledgeNodes.archivedAt,
        access: schema.knowledgeNodes.access,
        readOnly: schema.knowledgeNodes.readOnly,
      })
      .from(schema.knowledgeNodes)
      .where(eq(schema.knowledgeNodes.id, node.id));
    const existing = existingRows[0];
    const sameScope = !existing
      || (
        existing.workspaceId === scopeId
        && (existing.projectId ?? null) === (node.project_id ?? null)
      );
    const incomingUpdatedAt = typeof node.updated_at === "string"
      ? node.updated_at
      : null;
    const existingVersion = existing?.serverUpdatedAt ?? existing?.updatedAt ?? null;
    const incomingOlder = Boolean(
      existingVersion
      && (!incomingUpdatedAt || incomingUpdatedAt < existingVersion),
    );
    const clearsArchivedWithoutVersion = Boolean(existing?.archivedAt && !incomingUpdatedAt);
    const archivedVersionWins = Boolean(
      existing?.archivedAt
      && incomingUpdatedAt
      && existingVersion
      && incomingUpdatedAt <= existingVersion,
    );
    const canApplyNode = !protectedRow && sameScope && !incomingOlder && !(
      existing?.archivedAt
      && incomingUpdatedAt
      && existingVersion
      && incomingUpdatedAt <= existingVersion
    ) && !clearsArchivedWithoutVersion;
    // A canonical HTTP 200 without both an authenticated actor and a
    // workspace cannot establish a local ownership boundary.  Keep the
    // response read-only in memory and leave both live rows and memberships
    // untouched until a scoped sync can prove the projection.
    if (!authScope || !scopeId) return;
    const canonicalScopeKey = `${scopeId}|project:${node.project_id ?? ""}`;
    if (
      !schema.docsScopeMembership
      || !sameScope
      || incomingOlder
      || clearsArchivedWithoutVersion
      || archivedVersionWins
    ) return;
    // A canonical response must carry explicit ACL fields before a root or
    // child can seed a local visibility projection.  Missing fields stay
    // fail-closed rather than inheriting a write grant from an arbitrary row.
    if (typeof node.access !== "string" || typeof node.read_only !== "boolean") return;
    const memberships = await db
      .select({
        entityKey: schema.docsScopeMembership.entityKey,
        state: schema.docsScopeMembership.state,
        access: schema.docsScopeMembership.access,
        readOnly: schema.docsScopeMembership.readOnly,
        updatedAt: schema.docsScopeMembership.updatedAt,
      })
      .from(schema.docsScopeMembership)
      .where(and(
        eq(schema.docsScopeMembership.authScope, authScope),
        eq(schema.docsScopeMembership.scopeKey, canonicalScopeKey),
        eq(schema.docsScopeMembership.tableName, "knowledge_nodes"),
        or(
          eq(schema.docsScopeMembership.entityKey, node.id),
          eq(schema.docsScopeMembership.entityKey, node.parent_id ?? node.id),
        ),
      ));
    // Children require the exact parent projection in the same composite
    // scope.  Root nodes use their explicit canonical ACL fields; never fall
    // back to an arbitrary membership row for a missing/foreign parent.
    const malformedParent = node.parent_id === node.id;
    const inherited = node.parent_id == null
      ? {
          state: node.read_only || node.access === "read" ? "readonly" : "active",
          access: node.access,
          readOnly: node.read_only,
        }
      : malformedParent
        ? undefined
        : memberships.find((row) => row.entityKey === node.parent_id
          && (row.state === "active" || row.state === "readonly"));
    if (!inherited) {
      if (canApplyNode) {
        options.assertCurrent?.();
        const values = remoteDocsNodeValues(node, new Date().toISOString());
        db.transaction((tx) => {
          if (node.read_only === true || node.access === "read") advanceDocsPermissionReadEpoch();
          tx.insert(schema.knowledgeNodes)
            .values(values)
            .onConflictDoUpdate({
              target: schema.knowledgeNodes.id,
              set: remoteDocsNodeUpdateSet(values, node.created_at),
            })
            .run();
        });
      }
      return;
    }
    const inheritedReadOnly = Boolean(
      inherited.readOnly
      || inherited.state === "readonly"
      || inherited.access === "read",
    );
    // The process-local projection epoch is independent of wall clocks and
    // survives repeated readonly projections within the same clock tick.
    const permissionChangedDuringRead = options.permissionEpoch !== undefined
      && options.permissionEpoch !== docsPermissionEpoch;
    const readOnly = inheritedReadOnly || node.read_only === true || node.access === "read"
      || permissionChangedDuringRead;
    const access = readOnly
      ? "read"
      : node.access ?? inherited.access ?? "write";
    effectiveAccess = access;
    effectiveReadOnly = readOnly;
    const now = new Date().toISOString();
    const nodeForApply = { ...node, access, read_only: readOnly };
    const values = remoteDocsNodeValues(nodeForApply, now);
    options.assertCurrent?.();
    db.transaction((tx) => {
      if (readOnly) advanceDocsPermissionReadEpoch();
      if (canApplyNode) {
        tx.insert(schema.knowledgeNodes)
          .values(values)
          .onConflictDoUpdate({
            target: schema.knowledgeNodes.id,
            set: remoteDocsNodeUpdateSet(values, node.created_at),
          })
          .run();
      } else if (protectedRow && existing) {
        // Fresh canonical ACL is independent of a pending content edit.
        // Repair/downgrade only permission fields; preserve the draft and CAS.
        tx.update(schema.knowledgeNodes).set({ source: values.source, access, readOnly })
          .where(eq(schema.knowledgeNodes.id, node.id)).run();
      }
      upsertDocsScopeMembershipInWriter(writer, tx, {
        authScope,
        scopeKey: canonicalScopeKey,
        scopeId,
        projectId: node.project_id ?? null,
        tableName: "knowledge_nodes",
        entityKey: node.id,
        state: readOnly ? "readonly" : "active",
        access,
        readOnly,
        updatedAt: now,
      });
    });
    const committedToken = await getTokenSnapshot();
    if (
      committedToken.revision !== expectedToken.revision
      || committedToken.token !== expectedToken.token
    ) return;
    membershipApplied = true;
  });
  return {
    membershipApplied,
    ...(effectiveAccess ? { access: effectiveAccess } : {}),
    ...(effectiveReadOnly !== undefined ? { readOnly: effectiveReadOnly } : {}),
  };
}

export async function applyRemoteDocsNodeReadThrough(
  node: DocsNode,
  options: { permissionEpoch?: number; assertCurrent?: () => void } = {},
): Promise<{ membershipApplied: boolean; access?: string; readOnly?: boolean }> {
  return enqueueAuthScopeExclusive(() => applyRemoteDocsNodeReadThroughInternal(node, options));
}

function docsTxFirst<T = any>(query: any): T | null {
  if (typeof query?.get === "function") {
    return (query.get() as T | undefined) ?? null;
  }
  const rows = docsTxRows(query);
  return (rows?.[0] as T | undefined) ?? null;
}

function nullableConflictString(
  payload: Record<string, unknown>,
  snakeKey: string,
  camelKey: string,
  fallback: string | null,
): string | null {
  if (Object.prototype.hasOwnProperty.call(payload, snakeKey)) {
    const value = payload[snakeKey];
    return value == null ? null : String(value);
  }
  if (Object.prototype.hasOwnProperty.call(payload, camelKey)) {
    const value = payload[camelKey];
    return value == null ? null : String(value);
  }
  return fallback;
}

/** Read a conflict field while distinguishing an omitted key from an
 * explicit `null`.  Server snapshots are authoritative for keys they carry;
 * only genuinely omitted fields fall back to the current local row. */
function conflictValue(
  payload: Record<string, unknown>,
  snakeKey: string,
  camelKey: string,
  fallback: unknown,
): unknown {
  if (Object.prototype.hasOwnProperty.call(payload, snakeKey)) return payload[snakeKey];
  if (Object.prototype.hasOwnProperty.call(payload, camelKey)) return payload[camelKey];
  return fallback;
}

/** Merge a validated full server node onto the current row for remote mapping.
 *
 * The conflict endpoint normally returns every Docs field.  Keeping the
 * current value only for omitted optional fields preserves compatibility with
 * older servers while still requiring the identity/title/version fields in
 * the scope validator before any write is attempted.
 */
function conflictServerNode(
  payload: Record<string, unknown>,
  current: DocsNode,
): DocsNode {
  const updatedAt = nullableConflictString(
    payload,
    "updated_at",
    "updatedAt",
    current.updated_at,
  );
  const workspaceId = nullableConflictString(
    payload,
    "workspace_id",
    "workspaceId",
    current.workspace_id,
  );
  const projectId = nullableConflictString(
    payload,
    "project_id",
    "projectId",
    current.project_id,
  );
  const parentId = nullableConflictString(payload, "parent_id", "parentId", current.parent_id);
  const rootPageId = nullableConflictString(
    payload,
    "root_page_id",
    "rootPageId",
    current.root_page_id,
  );
  const title = typeof payload.title === "string" ? payload.title : current.title;
  const canonicalTitleValue = conflictValue(
    payload,
    "canonical_title",
    "canonicalTitle",
    undefined,
  );
  const aliasesValue = conflictValue(payload, "aliases", "aliases", current.aliases);
  const aliases = Array.isArray(aliasesValue)
    ? aliasesValue as string[]
    : aliasesValue == null ? [] : current.aliases;
  const bodyJsonValue = conflictValue(payload, "body_json", "bodyJson", current.body_json);
  const bodyJson = bodyJsonValue == null
    ? null
    : bodyJsonValue as Record<string, unknown>;
  const bodyText = nullableConflictString(payload, "body_text", "bodyText", current.body_text);
  const description = nullableConflictString(
    payload,
    "description",
    "description",
    current.description,
  );
  const sourceValue = conflictValue(payload, "source", "source", current.source);
  const accessValue = conflictValue(payload, "access", "access", current.access);
  const readOnlyValue = conflictValue(payload, "read_only", "readOnly", current.read_only);
  const nodeTypeValue = conflictValue(payload, "node_type", "nodeType", current.node_type);
  const explicitBlankValue = conflictValue(
    payload,
    "is_explicit_blank",
    "isExplicitBlank",
    undefined,
  );
  const displayPropsValue = conflictValue(
    payload,
    "display_props",
    "displayProps",
    current.display_props,
  );
  const queryJsonValue = conflictValue(payload, "query_json", "queryJson", current.query_json);
  const viewJsonValue = conflictValue(payload, "view_json", "viewJson", current.view_json);
  return {
    ...current,
    id: String(payload.id),
    workspace_id: workspaceId,
    parent_id: parentId,
    root_page_id: rootPageId,
    project_id: projectId,
    source: sourceValue == null ? null : sourceValue as DocsNode["source"],
    access: accessValue == null ? null : accessValue as DocsNode["access"],
    read_only: typeof readOnlyValue === "boolean"
      ? readOnlyValue
      : accessValue === "read",
    system_key: nullableConflictString(payload, "system_key", "systemKey", current.system_key),
    title,
    canonical_title: typeof canonicalTitleValue === "string" ? canonicalTitleValue : undefined,
    aliases,
    description,
    body_json: bodyJson,
    body_text: bodyText,
    node_type: (nodeTypeValue ?? "node") as DocsNode["node_type"],
    is_explicit_blank: typeof explicitBlankValue === "boolean"
      ? explicitBlankValue
      : undefined,
    display_props: displayPropsValue == null
      ? null
      : displayPropsValue as Record<string, unknown>,
    query_json: queryJsonValue == null
      ? null
      : queryJsonValue as Record<string, unknown>,
    view_json: viewJsonValue == null
      ? null
      : viewJsonValue as Record<string, unknown>,
    day_date: nullableConflictString(payload, "day_date", "dayDate", current.day_date),
    sort_order: typeof payload.sort_order === "number"
      ? payload.sort_order
      : typeof payload.sortOrder === "number"
        ? payload.sortOrder
        : current.sort_order,
    created_by: nullableConflictString(payload, "created_by", "createdBy", current.created_by),
    updated_by: nullableConflictString(payload, "updated_by", "updatedBy", current.updated_by),
    created_at: nullableConflictString(payload, "created_at", "createdAt", current.created_at),
    updated_at: updatedAt,
    archived_at: nullableConflictString(payload, "archived_at", "archivedAt", current.archived_at),
  };
}

function exactOutboxConflictRow(
  row: any,
  reference: OutboxConflictReference,
): boolean {
  return Boolean(
    row
      && row.opId === reference.opId
      && row.tableName === reference.tableName
      && row.action === reference.action
      && row.entityId === reference.entityId
      && row.payload === reference.payload
      && (row.baseUpdatedAt ?? null) === (reference.baseUpdatedAt ?? null)
      && JSON.stringify(row.basePayload ?? null)
        === JSON.stringify(reference.basePayload ?? null)
      && JSON.stringify(row.conflictPayload ?? null)
        === JSON.stringify(reference.conflictPayload ?? null)
      && Number(row.retryCount ?? 0) === reference.retryCount
      && (row.lastError ?? null) === reference.lastError
      && (row.blockedReason ?? null) === reference.blockedReason
      && reference.blockedReason == null
      && row.blockedReason == null
      && row.authScope === reference.authScope
      && (row.docsScopeKey ?? null) === (reference.docsScopeKey ?? null)
      && typeof row.lastError === "string"
      && row.lastError.startsWith("conflict:")
      && JSON.stringify(row.conflictPayload ?? null)
        === JSON.stringify(reference.conflictPayload ?? null),
  );
}

class DocsConflictAdoptionAbort extends Error {
  constructor(readonly reason: OutboxConflictResolutionResult["reason"]) {
    super(`Docs conflict adoption aborted: ${reason}`);
    this.name = "DocsConflictAdoptionAbort";
  }
}

/**
 * Atomically adopt a knowledge_nodes server conflict.
 *
 * Unlike the generic outbox callback helper, this operation owns the complete
 * SQLite write unit: it revalidates auth/scope/ACL, maps the server snapshot
 * with the same remote semantics used by pull, updates the live node and
 * deletes the exact conflict row in one transaction.  Foreground serialization
 * prevents a regular Docs edit from interleaving between the live update and
 * outbox CAS; a failed CAS rolls the transaction back.
 */
export async function adoptDocsNodeServerConflict(
  reference: OutboxConflictReference,
): Promise<OutboxConflictResolutionResult> {
  if (reference.tableName !== "knowledge_nodes" || reference.action !== "update") {
    return { ok: false, reason: "outbox_replaced" };
  }
  const initialScope = await getToken();
  const initialAuthScope = initialScope ? getTokenAuthScope(initialScope) : null;
  if (!initialAuthScope || initialAuthScope !== reference.authScope) {
    return { ok: false, reason: "auth_scope_changed" };
  }
  const initialServer = validateOutboxConflictServerScope(
    reference,
    reference.conflictPayload,
  );
  if (!initialServer.ok) return { ok: false, reason: initialServer.reason };
  const docsScopeKey = reference.docsScopeKey;
  if (!docsScopeKey) return { ok: false, reason: "docs_scope_missing" };

  try {
    return await runForegroundSqliteWrite(async () => {
      // The token is read immediately before entering the transaction.  A
      // queued operation must not adopt a row after an account switch.
      const token = await getToken();
      const authScope = token ? getTokenAuthScope(token) : null;
      if (!authScope || authScope !== reference.authScope) {
        return { ok: false, reason: "auth_scope_changed" };
      }
      const db = getDb();
      let outcome: OutboxConflictResolutionResult = {
        ok: false,
        reason: "outbox_replaced",
      };
      db.transaction((tx) => {
        const row = docsTxFirst<any>(
          tx
            .select()
            .from(schema.outbox)
            .where(eq(schema.outbox.opId, reference.opId)),
        );
        if (!exactOutboxConflictRow(row, reference)) return;

        const serverValidation = validateOutboxConflictServerScope(
          reference,
          row.conflictPayload,
        );
        if (!serverValidation.ok) {
          outcome = { ok: false, reason: serverValidation.reason };
          return;
        }
        const serverPayload = serverValidation.payload;
        const liveRow = docsTxFirst<DbNode>(
          tx
            .select()
            .from(schema.knowledgeNodes)
            .where(eq(schema.knowledgeNodes.id, reference.entityId)),
        );
        const liveSystemKey = typeof liveRow?.systemKey === "string"
          ? liveRow.systemKey.trim()
          : "";
        if (
          !liveRow
          || liveRow.readOnly === true
          || liveRow.access === "read"
          || liveRow.archivedAt != null
          || liveSystemKey === "project_information_root"
          || liveSystemKey.startsWith("project_information:")
          || docsScopeKeyForRow(liveRow) !== docsScopeKey
        ) {
          outcome = {
            ok: false,
            reason: docsScopeKeyForRow(liveRow) === docsScopeKey
              ? "node_not_writable"
              : "docs_scope_mismatch",
          };
          return;
        }
        if (!schema.docsScopeMembership) {
          outcome = { ok: false, reason: "docs_scope_missing" };
          return;
        }
        const memberships = docsTxRows(
          tx
            .select({
              state: schema.docsScopeMembership.state,
              access: schema.docsScopeMembership.access,
              readOnly: schema.docsScopeMembership.readOnly,
            })
            .from(schema.docsScopeMembership)
            .where(and(
              eq(schema.docsScopeMembership.authScope, reference.authScope),
              eq(schema.docsScopeMembership.scopeKey, docsScopeKey),
              eq(schema.docsScopeMembership.tableName, "knowledge_nodes"),
              eq(schema.docsScopeMembership.entityKey, reference.entityId),
            )),
        ) ?? [];
        const writableMembership = memberships.some((membership: any) =>
          membership.state === "active"
          && membership.access !== "read"
          && membership.readOnly !== true,
        );
        if (!writableMembership) {
          outcome = { ok: false, reason: "docs_scope_not_writable" };
          return;
        }
        const serverUpdatedAt = nullableConflictString(
          serverPayload,
          "updated_at",
          "updatedAt",
          null,
        );
        if (!serverUpdatedAt) {
          outcome = { ok: false, reason: "server_version_missing" };
          return;
        }
        const serverNode = conflictServerNode(serverPayload, toNode(liveRow));
        const values = remoteDocsNodeValues(serverNode, new Date().toISOString());
        tx
          .update(schema.knowledgeNodes)
          .set(remoteDocsNodeUpdateSet(values))
          .where(eq(schema.knowledgeNodes.id, reference.entityId))
          .run();

        const deleteResult = tx
          .delete(schema.outbox)
          .where(and(
            outboxMutationSnapshotCondition(reference.opId, reference),
            like(schema.outbox.lastError, "conflict:%"),
            isNull(schema.outbox.blockedReason),
          ))
          .run();
        // Expo SQLite returns a changes count.  Tiny compatibility doubles
        // used by migration tests may return void; the row was already read
        // and matched every CAS field above, so only an explicit non-one
        // count is treated as a failed delete.
        if (deleteResult != null && Number(deleteResult?.changes ?? 0) !== 1) {
          throw new DocsConflictAdoptionAbort("outbox_replaced");
        }
        outcome = { ok: true, serverPayload };
      });
      return outcome;
    });
  } catch (error) {
    if (error instanceof DocsConflictAdoptionAbort) {
      return { ok: false, reason: error.reason };
    }
    // A transaction failure is deliberately surfaced to the caller.  No
    // partial local/UI update is allowed when the transaction cannot commit.
    throw error;
  }
}

export type ClipIngestOutlineLine = {
  text: string;
  children?: string[];
};

/**
 * A user-visible multiline block created by ClipIngest.  The content is kept
 * in the normal knowledge-node body_json contract instead of a system-owned
 * verbatim collection on the topic node.
 */
export type ClipIngestDocBlockInput = {
  label: string;
  blockType: "markdown" | "code";
  content: string;
  /** Optional ClipIngest provenance metadata copied into the block body. */
  clipIngest?: Record<string, unknown>;
};

export type DocsSyncStagedRow = {
  tableName: string;
  entityKey: string;
  payload: Record<string, unknown> | null;
  isTombstone: boolean;
};

/** Maximum number of staged rows retained by one promotion read. */
export const DOCS_STAGED_PROMOTION_BATCH_SIZE = 256;
/** Use one SQLite set operation instead of row-sized JS membership snapshots. */
const DOCS_AUTHORITATIVE_MEMBERSHIP_SET_THRESHOLD = 1_024;

export type DocsSyncPromotionTelemetry = {
  /** Whether the compatibility in-memory input or SQLite staging was used. */
  source: "memory" | "staging";
  /** Number of staged rows applied during this promotion. */
  rowsRead: number;
  /** Number of bounded SQLite reads used by the promotion. */
  batches: number;
  /** Largest SQLite read retained at once. */
  maxBatchSize: number;
};

export type DocsSyncAuthoritative = {
  ids?: string[];
  scopeId?: string;
  digest?: string;
};

export type DocsScopeSetReconcile = {
  previousScopes: Array<{
    workspace_id: string;
    project_id?: string | null;
    source?: string;
    access?: string;
    read_only?: boolean;
  }>;
  newScopes: Array<{
    workspace_id: string;
    project_id?: string | null;
    source?: string;
    access?: string;
    read_only?: boolean;
  }>;
};

export type DocsPromotionPhase =
  | "building_sets" | "unchanged_receipt" | "membership_snapshot"
  | "protection" | "staging" | "reconcile" | "finalizing";

/** Finite, data-free outcome for the repository's persisted-receipt recheck. */
export type DocsPromotionRevalidation = {
  path: "validated_incremental" | "full_fallback" | "unchanged_receipt";
  reason:
    | "accepted"
    | "unchanged_receipt"
    | "engine_not_eligible"
    | "empty_cache_initial_snapshot"
    | "resuming_promotion"
    | "forced_full_fallback"
    | "missing_receipt_metadata"
    | "scope_set_changed"
    | "missing_receipt_rows"
    | "receipt_value_mismatch"
    | "saved_scope_mismatch";
};

export type DocsStagingProgress = {
  rowsRead: number;
  batchesRead: number;
  /** Processed rows, including conflict/tombstone handling and rolled-back work. */
  rowsApplied: number;
  /** Only normal, unprotected node UPSERTs; protected SQL has separate counters. */
  nodeUpsertRows: number;
  nodeUpsertBatches: number;
  unchangedNodes: number;
};

export type DocsSyncPromotionOptions = {
  /** Cumulative work, including rolled-back attempts; fixed numeric fields only. */
  onStagingProgress?: (progress: DocsStagingProgress) => void;
  /** Bounded diagnostics only; no SQL text, bindings or live payloads. */
  onPromotionPhase?: (phase: DocsPromotionPhase) => void;
  onSqliteProgress?: (progress: DocsSqliteProgress) => void;
  /** Optional safe checkpoint for the repository's persisted-receipt recheck. */
  onPromotionRevalidation?: (result: DocsPromotionRevalidation) => void;
  /** Called before native SQL and commit; a cancelled run must roll back. */
  assertActive?: () => void;
  runId: string;
  authScope: string;
  scopeId?: string;
  projectId?: string | null;
  scopeKey?: string;
  /** Immutable first-page server boundary of the staged snapshot. */
  snapshotServerTime?: string | null;
  /**
   * Compatibility input for older callers/tests.  The sync engine omits this
   * property so production promotion streams rows directly from SQLite.
   */
  staged?: DocsSyncStagedRow[];
  authoritative: Record<string, DocsSyncAuthoritative>;
  /** Full authoritative scope projection from the root page. */
  scopes?: Array<{
    workspace_id: string;
    project_id?: string | null;
    source?: string;
    access?: string;
    read_only?: boolean;
  }>;
  /** Reconcile the complete ACL scope set in this same promotion tx. */
  scopeSet?: DocsScopeSetReconcile;
  /**
   * The sync engine sets this only when a valid since watermark and unchanged
   * ACL/scope receipt prove the staged response is an incremental delta.
   * The promoter rechecks the persisted receipt before using the narrow path.
   */
  validatedIncremental?: boolean;
  /** True only when the engine selected an existing docs_sync_runs promoting row. */
  resumePromotion?: boolean;
  /** Commit metadata atomically with live promotion. */
  finalize?: {
    scopeDigest: string;
    serverTime: string;
    digestByTable: Record<string, string>;
    scopeDigestKey: string;
    scopeRevision?: string | null;
    scopeRevisionKey?: string;
    lastPulledKey: string;
    digestKeys: Record<string, string>;
    scopesKey?: string;
    /** Workspace identity used by local list/read filters. */
    workspaceKey?: string;
    workspaceId?: string;
  };
  force?: boolean;
};

function writableDocsPromotionScope(options: DocsSyncPromotionOptions, scopeKey: string) {
  return options.scopes?.find((scope) => docsScopeKeyFromEntry(scope) === scopeKey
    && scope.read_only === false && ["owner", "write"].includes(scope.access ?? ""));
}

function promotionScopeSignature(scopes: NonNullable<DocsSyncPromotionOptions["scopes"]>): string {
  return JSON.stringify(scopes.map((scope) => [
    scope.workspace_id, scope.project_id ?? null, scope.source ?? null,
    scope.access ?? null, scope.read_only ?? null,
  ]).sort((left, right) => JSON.stringify(left).localeCompare(JSON.stringify(right))));
}

type DocsPromotionRevalidationDecision = {
  accepted: boolean;
  reason: Exclude<DocsPromotionRevalidation["reason"], "unchanged_receipt">;
};

async function canPromoteValidatedIncrementalTx(
  tx: DocsSqliteAsyncTransaction,
  options: DocsSyncPromotionOptions,
  tableNames: readonly string[],
): Promise<DocsPromotionRevalidationDecision> {
  const finalize = options.finalize;
  if (!options.validatedIncremental) return { accepted: false, reason: "engine_not_eligible" };
  if (options.force || options.staged) return { accepted: false, reason: "forced_full_fallback" };
  if (!finalize || !finalize.scopeDigest || !finalize.scopeRevision || !finalize.scopeRevisionKey
    || !finalize.scopesKey || !finalize.workspaceKey || !finalize.workspaceId
    || !finalize.scopeDigestKey || !finalize.lastPulledKey
    || tableNames.some((table) => !finalize.digestKeys[table] || !finalize.digestByTable[table])) {
    return { accepted: false, reason: "missing_receipt_metadata" };
  }
  if (options.scopeSet && promotionScopeSignature(options.scopeSet.previousScopes)
    !== promotionScopeSignature(options.scopeSet.newScopes)) {
    return { accepted: false, reason: "scope_set_changed" };
  }
  const expectedKeys = [
    finalize.scopeDigestKey,
    finalize.scopeRevisionKey,
    finalize.lastPulledKey,
    finalize.scopesKey,
    finalize.workspaceKey,
    ...tableNames.map((table) => finalize.digestKeys[table]),
  ];
  const rows = await tx.getAllAsync<{
    table_name: string;
    cursor: string | null;
    last_pulled_at: string | null;
  }>(
    `SELECT table_name, cursor, last_pulled_at FROM sync_state
      WHERE table_name IN (${expectedKeys.map(() => "?").join(", ")})`,
    ...expectedKeys,
  );
  const saved = new Map(rows.map((row) => [row.table_name, row]));
  if (expectedKeys.some((key) => !saved.has(key))) {
    return { accepted: false, reason: "missing_receipt_rows" };
  }
  if (saved.get(finalize.scopeDigestKey)?.cursor !== finalize.scopeDigest
    || saved.get(finalize.scopeRevisionKey)?.cursor !== finalize.scopeRevision
    || saved.get(finalize.workspaceKey)?.cursor !== finalize.workspaceId
    || !saved.get(finalize.lastPulledKey)?.last_pulled_at
    || tableNames.some((table) => !saved.get(finalize.digestKeys[table])?.cursor)) {
    return { accepted: false, reason: "receipt_value_mismatch" };
  }
  try {
    const priorScopes = JSON.parse(saved.get(finalize.scopesKey)?.cursor ?? "null");
    if (!Array.isArray(priorScopes) || !options.scopes
      || promotionScopeSignature(priorScopes) !== promotionScopeSignature(options.scopes)) {
      return { accepted: false, reason: "saved_scope_mismatch" };
    }
  } catch { return { accepted: false, reason: "saved_scope_mismatch" }; }
  return { accepted: true, reason: "accepted" };
}

async function findStaleDocsMembershipKeysTx(
  tx: DocsSqliteAsyncTransaction,
  options: DocsSyncPromotionOptions,
  tableNames: readonly string[],
): Promise<Map<string, Set<string>>> {
  const stale = new Map<string, Set<string>>();
  for (const table of tableNames) {
    const ids = options.authoritative[table]?.ids;
    if (ids == null) continue;
    const rows = await tx.getAllAsync<{ entity_key: string }>(
      `WITH authority(entity_key) AS MATERIALIZED (
         SELECT CAST(value AS TEXT) FROM json_each(?)
       )
       SELECT membership.entity_key
         FROM docs_scope_membership AS membership
         LEFT JOIN authority ON authority.entity_key = membership.entity_key
        WHERE membership.auth_scope = ? AND membership.scope_key = ?
          AND membership.table_name = ? AND membership.state <> 'deleted'
          AND authority.entity_key IS NULL
        ORDER BY membership.entity_key ASC`,
      JSON.stringify(ids),
      options.authScope,
      options.scopeKey ?? `${options.scopeId ?? "personal"}|project:${options.projectId ?? ""}`,
      table,
    );
    if (rows.length) stale.set(table, new Set(rows.map((row) => row.entity_key)));
  }
  return stale;
}

function collectDocsPromotionKeys(
  rows: readonly { table_name: string; entity_key: string }[],
  stale: Map<string, Set<string>>,
): DocsPromotionKeysByTable {
  const keys: DocsPromotionKeysByTable = new Map();
  const add = (table: string, key: string): void => {
    const bucket = keys.get(table) ?? new Set<string>();
    bucket.add(key);
    keys.set(table, bucket);
  };
  for (const row of rows) add(row.table_name, row.entity_key);
  for (const [table, values] of stale) for (const key of values) add(table, key);
  // Relation cleanup needs the endpoint memberships to preserve the existing
  // in-scope guard, but dirty/outbox protection remains limited to actual
  // staged or stale relation keys.
  for (const [table, values] of [...keys]) {
    const leftTable = table === "knowledge_node_supertags" || table === "knowledge_field_values"
      ? "knowledge_nodes"
      : table === "knowledge_supertag_fields" ? "knowledge_supertags" : null;
    const rightTable = table === "knowledge_node_supertags" ? "knowledge_supertags"
      : table === "knowledge_field_values" ? "knowledge_fields"
        : table === "knowledge_supertag_fields" ? "knowledge_fields" : null;
    if (!leftTable || !rightTable) continue;
    for (const key of values) {
      const separator = key.indexOf(":");
      if (separator < 0) continue;
      add(leftTable, key.slice(0, separator));
      add(rightTable, key.slice(separator + 1));
    }
  }
  return keys;
}

function preservedDocsNodeWritable(
  options: DocsSyncPromotionOptions,
  scopeKey: string,
  payload: Record<string, unknown>,
  cached: { access?: string | null; readOnly?: boolean | null } | null | undefined,
): boolean {
  const scope = writableDocsPromotionScope(options, scopeKey);
  return Boolean(scope && payload.deleted !== true
    && payload.workspace_id === scope.workspace_id
    && (payload.project_id ?? null) === (scope.project_id ?? null)
    && payload.read_only === false && ["owner", "write"].includes(String(payload.access ?? ""))
    // Account cache loss does not revoke the explicit canonical ACL of a
    // scoped pending UPDATE. An existing restrictive row still wins.
    && (!cached || (cached.readOnly === false && ["owner", "write"].includes(cached.access ?? ""))));
}

/**
 * Bounded provenance metadata forwarded through Docs outbox.  This is
 * intentionally not a body/content transport: raw source text, local paths,
 * secrets and arbitrary planner fields are discarded before SQLite/HTTP.
 */
export type ClipIngestSourceRef = Record<string, unknown>;

const CLIP_SOURCE_REF_TYPES = new Set([
  "input",
  "direct",
  "supplemental",
  "attachment",
]);
const CLIP_SOURCE_REF_KEYS = new Set([
  "source_id",
  "source_type",
  "url",
  "used",
  "acquisition_status",
  "provider",
  "upload_id",
  "file_name",
  "mime_type",
  "sha256",
  "kind",
  "label",
  "start_line",
  "end_line",
  "char_count",
  "line_count",
  "blank_line_count",
]);

// Keep local provenance as metadata only. The server rejects absolute paths
// and traversal; applying the same guard before SQLite avoids leaking host
// directories/usernames and prevents a known 400 from being retried.
const SOURCE_REF_ABSOLUTE_PATH_PATTERN = /^(?:[A-Za-z]:[\\/]|\\\\|\/|~(?:[\\/]|$))/;
const SOURCE_REF_PATH_TRAVERSAL_PATTERN = /(?:^|[\\/])\.\.(?:[\\/]|$)/;

function boundedSourceRefText(value: unknown, limit: number): string {
  return String(value ?? "")
    .replace(/[\r\n\t]+/g, " ")
    .replace(/\s{2,}/g, " ")
    .trim()
    .slice(0, limit);
}

function sanitizeSourceRefFileName(value: unknown): string {
  const text = boundedSourceRefText(value, 500);
  if (
    !text
    || SOURCE_REF_ABSOLUTE_PATH_PATTERN.test(text)
    || SOURCE_REF_PATH_TRAVERSAL_PATTERN.test(text)
    || /^[A-Za-z]:/.test(text)
    || /[\\/]/.test(text)
  ) {
    return "";
  }
  return text;
}

/** Sanitize optional source_refs before they enter a local outbox payload. */
export function sanitizeClipIngestSourceRefs(value: unknown): ClipIngestSourceRef[] {
  if (!Array.isArray(value)) return [];
  const result: ClipIngestSourceRef[] = [];
  for (const item of value.slice(0, 32)) {
    if (!item || typeof item !== "object" || Array.isArray(item)) continue;
    const raw = item as Record<string, unknown>;
    const ref: ClipIngestSourceRef = {};
    let rejectRef = false;
    for (const key of CLIP_SOURCE_REF_KEYS) {
      if (!(key in raw)) continue;
      const current = raw[key];
      if (["used"].includes(key)) {
        if (typeof current === "boolean") ref[key] = current;
        continue;
      }
      if (["start_line", "end_line", "char_count", "line_count", "blank_line_count"].includes(key)) {
        const numeric = Number(current);
        if (Number.isInteger(numeric) && numeric >= 0 && numeric <= 1_000_000) {
          ref[key] = numeric;
        }
        continue;
      }
      const text = boundedSourceRefText(current, key === "url" ? 2048 : 500);
      if (!text) continue;
      if (key === "file_name") {
        const safeFileName = sanitizeSourceRefFileName(current);
        if (!safeFileName) continue;
        ref[key] = safeFileName;
        continue;
      }
      if (
        SOURCE_REF_ABSOLUTE_PATH_PATTERN.test(text)
        || SOURCE_REF_PATH_TRAVERSAL_PATTERN.test(text)
        || /^[A-Za-z]:/.test(text)
      ) {
        continue;
      }
      // docs_sync rejects credentials and secret query keys in any
      // URL-looking value. Drop the field locally so an invalid provenance
      // ref can never be retried from SQLite/outbox.
      if (text.includes("://") && !isSafeSourceRefUrl(text)) {
        rejectRef = true;
        break;
      }
      if (key === "source_id") {
        if (text === "input") {
          ref[key] = "source:0";
          continue;
        }
        const direct = /^direct:(\d+)$/.exec(text);
        if (direct) {
          ref[key] = `source:${Number(direct[1])}`;
          continue;
        }
      }
      if (key === "source_type" && !CLIP_SOURCE_REF_TYPES.has(text)) continue;
      if (key === "url") {
        const canonical = canonicalizeIngestUrl(text);
        if (!canonical) {
          rejectRef = true;
          break;
        }
        ref[key] = canonical;
        continue;
      }
      if (key === "sha256" && !/^[0-9a-f]{64}$/i.test(text)) continue;
      ref[key] = text;
    }
    if (rejectRef) continue;
    if (ref.source_id || ref.url || ref.upload_id) result.push(ref);
  }
  return result;
}

function clipIngestKeyChunks(values: readonly string[]): string[][] {
  const chunks: string[][] = [];
  for (let i = 0; i < values.length; i += 400) chunks.push(values.slice(i, i + 400));
  return chunks;
}

/** Captures exactly the persisted context from which an append is planned. */
function clipIngestSnapshot(db: Pick<ReturnType<typeof getDb>, "select">, nodeId: string): string {
  const node = db.select().from(schema.knowledgeNodes).where(eq(schema.knowledgeNodes.id, nodeId)).get();
  const children = db.select().from(schema.knowledgeNodes).where(and(eq(schema.knowledgeNodes.parentId, nodeId), isNull(schema.knowledgeNodes.archivedAt))).all().sort((a, b) => a.id.localeCompare(b.id));
  const fields = db.select().from(schema.knowledgeFieldValues).where(eq(schema.knowledgeFieldValues.nodeId, nodeId)).all().sort((a, b) => a.fieldId.localeCompare(b.fieldId));
  const tags = db.select().from(schema.knowledgeNodeSupertags).where(eq(schema.knowledgeNodeSupertags.nodeId, nodeId)).all().sort((a, b) => a.supertagId.localeCompare(b.supertagId));
  return JSON.stringify({ node, children, fields, tags });
}

export async function getClipIngestSnapshot(nodeId: string): Promise<string> {
  return getDb().transaction((tx) => clipIngestSnapshot(tx, nodeId));
}

/** Find only visible, non-archived topics beneath the requested target. */
export async function findClipIngestDuplicate(
  targetId: string, keys: readonly string[], normalizedUrls: readonly string[],
): Promise<{ node: DocsNode; children: DocsNode[] } | null> {
  if (!keys.length && !normalizedUrls.length) return null;
  const token = await getToken();
  const authScope = token ? getTokenAuthScope(token) : "";
  const rows: Array<typeof schema.localClipIngestKeys.$inferSelect> = [];
  for (const chunk of clipIngestKeyChunks(keys)) rows.push(...await getDb().select().from(schema.localClipIngestKeys).where(and(
    eq(schema.localClipIngestKeys.authScope, authScope), inArray(schema.localClipIngestKeys.key, chunk),
  )));
  const outline = await docsRepo.listOutline(targetId);
  const childrenByParent = new Map<string, DocsNode[]>();
  for (const node of outline) {
    if (!node.parent_id) continue;
    const list = childrenByParent.get(node.parent_id) ?? [];
    list.push(node); childrenByParent.set(node.parent_id, list);
  }
  const allowed = new Map<string, DocsNode>();
  const queue = [...(childrenByParent.get(targetId) ?? [])];
  while (queue.length) {
    const node = queue.shift()!;
    if (allowed.has(node.id)) continue;
    allowed.set(node.id, node); queue.push(...(childrenByParent.get(node.id) ?? []));
  }
  const candidates = new Map<string, DocsNode>();
  for (const row of rows) { const node = allowed.get(row.nodeId); if (node) candidates.set(node.id, node); }
  const urls = new Set(normalizedUrls);
  for (const node of allowed.values()) {
    if (!urls.has(node.title) || !node.parent_id) continue;
    const parent = allowed.get(node.parent_id);
    if (parent) candidates.set(parent.id, parent);
  }
  const node = [...candidates.values()].sort((a, b) => (b.updated_at ?? '').localeCompare(a.updated_at ?? '') || a.id.localeCompare(b.id))[0];
  return node ? { node, children: await docsRepo.listChildren(node.id) } : null;
}

export type ClipIngestTreeInput = {
  parentId: string;
  rootPageId?: string | null;
  projectId?: string | null;
  dedupe?: { keys: readonly string[]; lookupKeys?: readonly string[]; lookupUrls?: readonly string[]; existingNodeId?: string | null; expectedSnapshot?: string; decision: "create" | "append" | "duplicate_skip" };
  title: string;
  description?: string | null;
  items?: readonly ({ text: string } | { block: ClipIngestDocBlockInput })[];
  supertagId?: string | null;
  fieldValues?: Record<string, string | string[]>;
  bodyJson?: Record<string, unknown> | null;
  sourceRefs?: readonly unknown[];
  sortOrder: number;
  outline: readonly ClipIngestOutlineLine[];
  blocks?: readonly ClipIngestDocBlockInput[];
  /** Durable operation receipt to complete in the same SQLite transaction. */
  operation?: {
    id: string;
    operationKey: string;
    authScope: string;
    result: Record<string, unknown>;
  };
};

/**
 * ローカル ClipIngest 専用の一括作成。
 *
 * 取り込み親・アウトライン子・各 knowledge_nodes の outbox を同じ SQLite
 * transaction に載せる。通常の createNode を連続呼び出しすると途中の
 * outline 作成失敗で親だけが残り、次の保留再送で二重取り込みになるため、
 * この経路では transaction の外へ書き込みを出さない。
 */
export async function createClipIngestTree(
  input: ClipIngestTreeInput,
): Promise<DocsNode & { clipIngestAction?: "create" | "append" | "duplicate_skip" }> {
  const title = String(input.title ?? "").trim();
  const parentId = String(input.parentId ?? "").trim();
  const sortOrder = Number(input.sortOrder);
  if (!parentId || !title || !Number.isFinite(sortOrder)) {
    throw new Error("ClipIngestツリーの入力が不正です");
  }
  const bodyJson = input.bodyJson ?? null;
  const sourceRefs = sanitizeClipIngestSourceRefs(input.sourceRefs);
  // SQLite/Drizzle の JSON mode が commit 時に失敗しないよう、循環値を
  // transaction 開始前に検証しておく。
  try {
    if (bodyJson !== null) JSON.stringify(bodyJson);
  } catch {
    throw new Error("ClipIngest本文JSONをシリアライズできません");
  }
  // Shared Personal subtree / Project Docs may be read-only.  Check the
  // parent before creating the local tree so an offline edit cannot enqueue
  // a mutation that the server will reject after ACL revocation.
  const parentRow = await getNodeRow(parentId);
  assertDocsWritable(parentRow);
  if (
    input.projectId !== undefined
    && (input.projectId ?? null) !== (parentRow?.projectId ?? null)
  ) {
    throw new Error("親nodeと作成対象Projectが一致しません");
  }
  const outline = input.outline.map((line) => ({
    text: String(line.text ?? "").trim(),
    children: (line.children ?? [])
      .map((child) => String(child ?? "").trim())
      .filter(Boolean),
  })).filter((line) => line.text.length > 0);
  const blocks = (input.blocks ?? []).map((block) => {
    const label = String(block.label ?? "").trim().slice(0, 500);
    const content = String(block.content ?? "").replace(/\r\n?/g, "\n");
    if (!label || !content) throw new Error("ClipIngest本文blockの入力が不正です");
    if (block.blockType !== "markdown" && block.blockType !== "code") {
      throw new Error("ClipIngest本文blockの種別が不正です");
    }
    let clipIngest: Record<string, unknown> | undefined;
    if (block.clipIngest !== undefined) {
      try {
        const serialized = JSON.stringify(block.clipIngest);
        clipIngest = JSON.parse(serialized) as Record<string, unknown>;
      } catch {
        throw new Error("ClipIngest本文blockのメタデータをシリアライズできません");
      }
    }
    return { label, content, blockType: block.blockType, clipIngest };
  });
  const validateItem = (item: { text: string } | { block: ClipIngestDocBlockInput }) => {
    if ("text" in item) {
      if (!item.text.trim()) throw new Error("ClipIngest行が空です");
      return;
    }
    const block = item.block;
    const meta = block.clipIngest;
    const content = block.content;
    if (!block.label.trim() || !content || !["code", "markdown"].includes(block.blockType)
      || content.includes("\r") || !meta || meta.schema_version !== 5
      || typeof meta.source_id !== "string" || typeof meta.source_type !== "string"
      || !Number.isInteger(meta.start_line) || !Number.isInteger(meta.end_line)
      || Number(meta.start_line) < 1 || Number(meta.end_line) < Number(meta.start_line)
      || meta.sha256 !== sha256Hex(content) || meta.char_count !== [...content].length
      || meta.line_count !== content.split("\n").length
      || meta.blank_line_count !== content.split("\n").filter((line) => line === "").length) {
      throw new Error("ClipIngest本文blockの完全性検証に失敗しました");
    }
  };
  input.items?.forEach(validateItem);
  const tokenValue = await getToken();
  const token = Boolean(tokenValue);
  const authScope = tokenValue ? getTokenAuthScope(tokenValue) : null;
  if (
    input.operation
    && (!authScope || authScope !== input.operation.authScope)
  ) {
    throw new Error("ClipIngest operationの認証スコープが変わりました");
  }
  // A scoped local write must carry the same read projection as its parent.
  // The live row/outbox alone is not enough after a restart: membership-aware
  // reads intentionally hide dirty rows whose composite scope is not active
  // for the current account.  Personal/unscoped rows (workspaceId = null) do
  // not need a membership row and retain the legacy dirty-row visibility path.
  const localScopeKey = docsScopeKeyForRow(parentRow);
  const requiresScopedMembership = Boolean(
    schema.docsScopeMembership
    && parentRow?.workspaceId
    && localScopeKey
  );
  if (requiresScopedMembership && !authScope) {
    throw new Error("現在の認証スコープを確認できないためDocsへ保存できません");
  }
  const db = getDb();
  const now = new Date().toISOString();
  const rootPageId = input.rootPageId ?? parentId;
  const inheritedWorkspaceId = parentRow?.workspaceId ?? null;
  const inheritedProjectId = input.projectId !== undefined
    ? input.projectId ?? null
    : parentRow?.projectId ?? null;
  const inheritedSource = parentRow?.source ?? (inheritedProjectId ? "project" : "personal");
  const inheritedAccess = parentRow?.access ?? "write";
  const inheritedReadOnly = parentRow?.readOnly ?? false;
  let rootId = randomId();
  let rootNode: DocsNode = {
    id: rootId,
    workspace_id: inheritedWorkspaceId,
    parent_id: parentId,
    root_page_id: rootPageId,
    project_id: inheritedProjectId,
    source: inheritedSource,
    access: inheritedAccess,
    read_only: inheritedReadOnly,
    system_key: null,
    title,
    aliases: [],
    description: input.description ?? null,
    body_json: bodyJson,
    // Keep the same title/body_text mirror as the server writer.  Typed
    // multiline content lives in body_json.content, never in this field.
    body_text: title,
    node_type: "node",
    display_props: null,
    query_json: null,
    view_json: null,
    day_date: null,
    sort_order: sortOrder,
    created_by: null,
    updated_by: null,
    created_at: now,
    updated_at: now,
    archived_at: null,
  };

  let durableResultJson: string | null = null;
  if (input.operation) {
    try {
      durableResultJson = JSON.stringify({
        ...input.operation.result,
        changed_node_id: rootId,
        changed_node_title: rootNode.title,
        open_node_id: rootId,
        open_node_title: rootNode.title,
      });
    } catch {
      throw new Error("ClipIngest operation結果をシリアライズできません");
    }
  }
  const nodes: DocsNode[] = [rootNode];
  let lineOrder = 1024;
  for (const line of outline) {
    const lineId = randomId();
    nodes.push({
      ...rootNode,
      id: lineId,
      parent_id: rootId,
      root_page_id: rootPageId,
      title: line.text,
      body_text: line.text,
      body_json: null,
      sort_order: lineOrder,
    });
    lineOrder += 1024;
    let childOrder = 1024;
    for (const childTitle of line.children ?? []) {
      nodes.push({
        ...rootNode,
        id: randomId(),
        parent_id: lineId,
        root_page_id: rootPageId,
        title: childTitle,
        body_text: childTitle,
        body_json: null,
        sort_order: childOrder,
      });
      childOrder += 1024;
    }
  }
  // Typed blocks are regular editable child nodes.  Keep them after the
  // semantic outline so the topic/title and its claims remain the first rows,
  // while preserving block order exactly as supplied by ClipIngest.
  let blockOrder = Math.max(lineOrder, 1024);
  for (const block of blocks) {
    const blockId = randomId();
    const blockBody: Record<string, unknown> = {
      format: "doc_block",
      block_type: block.blockType,
      content: block.content,
      label: block.label,
      ...(block.clipIngest ? { clip_ingest: block.clipIngest } : {}),
    };
    nodes.push({
      ...rootNode,
      id: blockId,
      parent_id: rootId,
      root_page_id: rootPageId,
      title: block.label,
      body_text: block.label,
      body_json: blockBody,
      sort_order: blockOrder,
    });
    blockOrder += 1024;
  }
  if (input.items) {
    nodes.splice(1);
    let order = 1024;
    for (const item of input.items) {
      const block = "block" in item ? item.block : null;
      const label = block ? block.label : ("text" in item ? item.text : "");
      nodes.push({ ...rootNode, id: randomId(), parent_id: rootId,
        title: label, description: null, body_text: label,
        body_json: block ? { format: "doc_block", block_type: block.blockType,
          content: block.content, label: block.label, clip_ingest: block.clipIngest } : null,
        sort_order: order });
      order += 1024;
    }
  }
  const nodeValues = (node: DocsNode) => ({
    id: node.id,
    workspaceId: node.workspace_id ?? null,
    parentId: node.parent_id,
    rootPageId: node.root_page_id,
    projectId: node.project_id,
    source: node.source ?? "personal",
    access: node.access ?? "write",
    readOnly: node.read_only ?? false,
    systemKey: null,
    title: node.title,
    aliases: [],
    description: node.description,
    bodyJson: node.body_json,
    bodyText: node.body_text,
    nodeType: "node",
    displayProps: null,
    queryJson: null,
    viewJson: null,
    dayDate: null,
    sortOrder: node.sort_order,
    createdBy: null,
    updatedBy: null,
    createdAt: now,
    updatedAt: now,
    serverUpdatedAt: null,
    dirty: true,
    conflictPayload: null,
    archivedAt: null,
  });
  const outboxValues = (node: DocsNode) => ({
    opId: randomId(),
    createdAt: Date.now(),
    tableName: "knowledge_nodes",
    action: "create",
    entityId: node.id,
    authScope,
    docsScopeKey: node.workspace_id
      ? `${node.workspace_id}|project:${node.project_id ?? ""}`
      : null,
    payload: JSON.stringify({
      id: node.id,
      workspace_id: node.workspace_id,
      parent_id: node.parent_id,
      project_id: node.project_id,
      title: node.title,
      ...(node.body_text !== null ? { body_text: node.body_text } : {}),
      description: node.description,
      node_type: "node",
      day_date: null,
      sort_order: node.sort_order,
      ...(node.body_json ? { body_json: node.body_json } : {}),
      ...((node.id === rootId || Boolean(input.dedupe?.existingNodeId)) && sourceRefs.length
        ? { source_refs: sourceRefs }
        : {}),
    }),
    baseUpdatedAt: null,
    basePayload: null,
    conflictPayload: null,
    retryCount: 0,
    lastError: null,
    blockedReason: node.workspace_id ? null : "docs_scope_ambiguous",
  });

  let replayNodeId: string | null = null;
  let actualAction = input.dedupe?.decision ?? "create";
  let queuedClipMutation = false;

  // Complete foreground write unit: operation receipt + Docs nodes + outbox.
  // Nothing awaits inside the native transaction, so any failure rolls back
  // the entire unit and cannot leave a tree that replay would duplicate.
  await runForegroundSqliteWrite(() => {
    db.transaction((tx) => {
      if (input.operation) {
        const journal = tx
          .select({
            status: schema.pendingClipIngests.status,
            delivery: schema.pendingClipIngests.delivery,
            resultJson: schema.pendingClipIngests.resultJson,
          })
          .from(schema.pendingClipIngests)
          .where(
            and(
              eq(schema.pendingClipIngests.id, input.operation.id),
              eq(
                schema.pendingClipIngests.operationKey,
                input.operation.operationKey,
              ),
              eq(
                schema.pendingClipIngests.authScope,
                input.operation.authScope,
              ),
            ),
          )
          .get();
        if (!journal) {
          throw new Error("ClipIngest operation journalが見つかりません");
        }
        if (journal.status === "local_succeeded") {
          try {
            const receipt = JSON.parse(String(journal.resultJson || "{}")) as {
              open_node_id?: unknown;
            };
            if (typeof receipt.open_node_id !== "string") {
              throw new Error("missing open_node_id");
            }
            replayNodeId = receipt.open_node_id;
            return;
          } catch {
            throw new Error("ClipIngest operation receiptが壊れています");
          }
        }
        if (
          journal.status !== "local_pending"
          || journal.delivery !== "local"
        ) {
          throw new Error(
            `ClipIngest local operation is not writable: ${journal.status}`,
          );
        }
      }

      // Validate the parent's current membership in the same SQLite snapshot
      // as the child inserts.  Copying the stale access/read_only fields from
      // the live parent row would re-expose a revoked or downgraded scope.
      let membershipForCreate: {
        scopeId: string;
        projectId: string | null;
        access: string | null;
        readOnly: boolean | null;
      } | null = null;
      if (requiresScopedMembership) {
        const parentMembership = tx
          .select({
            scopeId: schema.docsScopeMembership.scopeId,
            projectId: schema.docsScopeMembership.projectId,
            state: schema.docsScopeMembership.state,
            access: schema.docsScopeMembership.access,
            readOnly: schema.docsScopeMembership.readOnly,
          })
          .from(schema.docsScopeMembership)
          .where(
            and(
              eq(schema.docsScopeMembership.authScope, authScope!),
              eq(schema.docsScopeMembership.scopeKey, localScopeKey!),
              eq(schema.docsScopeMembership.tableName, "knowledge_nodes"),
              eq(schema.docsScopeMembership.entityKey, parentId),
            ),
          )
          .get();
        const parentWritable = Boolean(
          parentMembership
          && parentMembership.state === "active"
          && parentMembership.readOnly !== true
          && parentMembership.access !== "read"
          && parentRow?.readOnly !== true
          && parentRow?.access !== "read",
        );
        const scopeId = String(
          parentMembership?.scopeId ?? parentRow?.workspaceId ?? "",
        ).trim();
        if (!parentWritable || !scopeId) {
          throw new Error(
            "取り込み先Docsの現在の認証スコープ権限を確認できないため保存できません",
          );
        }
        membershipForCreate = {
          scopeId,
          projectId: parentMembership?.projectId
            ?? parentRow?.projectId
            ?? null,
          access: parentMembership?.access
            ?? parentRow?.access
            ?? null,
          readOnly: parentMembership?.readOnly
            ?? parentRow?.readOnly
            ?? false,
        };
      }

      if (input.dedupe) {
        const scope = authScope ?? "";
        const lookupKeys = input.dedupe.lookupKeys ?? input.dedupe.keys;
        const belowTarget = (id: string): boolean => {
          const seen = new Set<string>(); let current: string | null = id;
          while (current && !seen.has(current)) {
            if (current === parentId) return true;
            seen.add(current);
            const row: { parentId: string | null; archivedAt: string | null } | undefined = tx.select({ parentId: schema.knowledgeNodes.parentId, archivedAt: schema.knowledgeNodes.archivedAt }).from(schema.knowledgeNodes).where(eq(schema.knowledgeNodes.id, current)).get();
            if (!row || row.archivedAt) return false;
            current = row.parentId;
          }
          return false;
        };
        const matches: Array<typeof schema.localClipIngestKeys.$inferSelect> = [];
        for (const chunk of clipIngestKeyChunks(lookupKeys)) matches.push(...tx.select().from(schema.localClipIngestKeys).where(and(
          eq(schema.localClipIngestKeys.authScope, scope), inArray(schema.localClipIngestKeys.key, chunk),
        )).all().filter((row) => belowTarget(row.nodeId)));
        const expected = input.dedupe.existingNodeId ?? null;
        const visible = (id: string) => {
          if (!requiresScopedMembership) return true;
          const membership = tx.select().from(schema.docsScopeMembership).where(and(
            eq(schema.docsScopeMembership.authScope, authScope!), eq(schema.docsScopeMembership.scopeKey, localScopeKey!),
            eq(schema.docsScopeMembership.tableName, "knowledge_nodes"), eq(schema.docsScopeMembership.entityKey, id),
          )).get();
          return Boolean(membership && membership.state === "active");
        };
        const candidateIds = new Set(matches.filter((row) => visible(row.nodeId)).map((row) => row.nodeId));
        const lookupUrls = input.dedupe.lookupUrls ?? [];
        for (const chunk of clipIngestKeyChunks(lookupUrls)) {
          const urlRows = tx.select().from(schema.knowledgeNodes).where(and(inArray(schema.knowledgeNodes.title, chunk), isNull(schema.knowledgeNodes.archivedAt))).all();
          for (const row of urlRows) if (row.parentId && belowTarget(row.parentId) && row.parentId !== parentId && visible(row.id) && visible(row.parentId)) candidateIds.add(row.parentId);
        }
        const candidateRows = [...candidateIds].map((id) => tx.select().from(schema.knowledgeNodes).where(eq(schema.knowledgeNodes.id, id)).get()).filter((row): row is NonNullable<typeof row> => Boolean(row && !row.archivedAt && row.workspaceId === inheritedWorkspaceId && row.projectId === inheritedProjectId));
        candidateRows.sort((a, b) => (b.updatedAt ?? "").localeCompare(a.updatedAt ?? "") || a.id.localeCompare(b.id));
        if ((candidateRows[0]?.id ?? null) !== expected) throw new Error("CLIP_INGEST_DUPLICATE_CHANGED");
        if (expected) {
          const existing = tx.select().from(schema.knowledgeNodes).where(eq(schema.knowledgeNodes.id, expected)).get();
          if (!existing || !belowTarget(expected) || existing.archivedAt || existing.readOnly || existing.access === "read" || existing.workspaceId !== inheritedWorkspaceId || existing.projectId !== inheritedProjectId) throw new Error("CLIP_INGEST_DUPLICATE_CHANGED");
          if (requiresScopedMembership) {
            const member = tx.select().from(schema.docsScopeMembership).where(and(
              eq(schema.docsScopeMembership.authScope, authScope!), eq(schema.docsScopeMembership.scopeKey, localScopeKey!),
              eq(schema.docsScopeMembership.tableName, "knowledge_nodes"), eq(schema.docsScopeMembership.entityKey, expected),
            )).get();
            if (!member || member.state !== "active" || member.readOnly || member.access === "read") throw new Error("CLIP_INGEST_DUPLICATE_CHANGED");
          }
          if (input.dedupe.expectedSnapshot !== undefined && clipIngestSnapshot(tx, expected) !== input.dedupe.expectedSnapshot) throw new Error("CLIP_INGEST_DUPLICATE_CHANGED");
          rootNode = toNode(existing); rootId = existing.id;
          const existingChildren = tx.select().from(schema.knowledgeNodes).where(and(
            eq(schema.knowledgeNodes.parentId, rootId), isNull(schema.knowledgeNodes.archivedAt),
          )).all();
          const signatures = new Set(existingChildren.map((row) => row.bodyJson && typeof row.bodyJson === "object" && (row.bodyJson as Record<string, unknown>).format === "doc_block"
            ? `block:${String((row.bodyJson as Record<string, unknown>).content ?? "")}` : `text:${row.title}`));
          const additions = actualAction === "append" ? nodes.slice(1).filter((node) => {
            const signature = node.body_json?.format === "doc_block" ? `block:${String(node.body_json.content ?? "")}` : `text:${node.title}`;
            if (signatures.has(signature)) return false;
            signatures.add(signature); return true;
          }) : [];
          const isUrl = (value: string) => /^https?:\/\//i.test(value);
          const firstUrl = Math.min(...existingChildren.filter((row) => isUrl(row.title)).map((row) => row.sortOrder ?? 0));
          const prior = existingChildren.filter((row) => !isUrl(row.title) && (row.sortOrder ?? 0) < firstUrl).map((row) => row.sortOrder ?? 0);
          const lower = prior.length ? Math.max(...prior) : (Number.isFinite(firstUrl) ? firstUrl - 1024 : 0);
          let index = 0;
          for (const node of additions.filter((n) => !isUrl(n.title))) {
            index++;
            node.parent_id = rootId; node.root_page_id = existing.rootPageId;
            node.sort_order = Number.isFinite(firstUrl) ? lower + (firstUrl - lower) * index / (additions.length + 1) : lower + index * 1024;
          }
          let last = Math.max(0, ...existingChildren.map((row) => row.sortOrder ?? 0), ...additions.filter((n) => !isUrl(n.title)).map((n) => n.sort_order ?? 0));
          for (const node of additions.filter((n) => isUrl(n.title))) { node.parent_id = rootId; node.root_page_id = existing.rootPageId; node.sort_order = last += 1024; }
          nodes.splice(0, nodes.length, ...additions);
          if (!additions.length) actualAction = "duplicate_skip";
        } else if (actualAction !== "create") {
          throw new Error("CLIP_INGEST_DUPLICATE_CHANGED");
        }
        for (const key of new Set(input.dedupe.keys)) {
          tx.insert(schema.localClipIngestKeys).values({ authScope: scope, targetId: parentId, key, nodeId: rootId }).onConflictDoNothing().run();
        }
      }
      for (const node of nodes) {
        tx.insert(schema.knowledgeNodes).values(nodeValues(node)).run();
      }
      for (const node of nodes) {
        if (node.body_json?.format !== "doc_block") continue;
        const persisted = tx.select().from(schema.knowledgeNodes).where(eq(schema.knowledgeNodes.id, node.id)).get();
        const body = persisted?.bodyJson as Record<string, unknown> | null;
        if (!body || JSON.stringify(body) !== JSON.stringify(node.body_json)) throw new Error("ClipIngest本文block保存後検証に失敗しました");
      }
      if (membershipForCreate) {
        for (const node of nodes) {
          tx.insert(schema.docsScopeMembership)
            .values({
              authScope: authScope!,
              scopeKey: localScopeKey!,
              scopeId: membershipForCreate.scopeId,
              projectId: membershipForCreate.projectId,
              tableName: "knowledge_nodes",
              entityKey: node.id,
              state: "active",
              access: membershipForCreate.access,
              readOnly: membershipForCreate.readOnly,
              updatedAt: now,
            })
            .run();
        }
      }
      if (token) {
        for (const node of nodes) {
          const values = outboxValues(node);
          tx.insert(schema.outbox).values(values).run();
          if (values.authScope && values.blockedReason == null) queuedClipMutation = true;
        }
      }
      const relations: Array<{ tableName: string; entityId: string; payload: Record<string, unknown> }> = [];
      if (input.supertagId && actualAction === "create") {
        tx.insert(schema.knowledgeNodeSupertags).values({ nodeId: rootId, supertagId: input.supertagId, createdAt: now, updatedAt: now, dirty: true }).run();
        relations.push({ tableName: "knowledge_node_supertags", entityId: `${rootId}:${input.supertagId}`, payload: { node_id: rootId, supertag_id: input.supertagId } });
      }
      for (const [fieldId, value] of Object.entries(input.dedupe?.decision === "duplicate_skip" ? {} : input.fieldValues ?? {})) {
        if (actualAction !== "create") {
          const current = tx.select().from(schema.knowledgeFieldValues).where(and(eq(schema.knowledgeFieldValues.nodeId, rootId), eq(schema.knowledgeFieldValues.fieldId, fieldId))).get();
          if (current && ((current.valueJson != null && current.valueJson !== "" && (!Array.isArray(current.valueJson) || current.valueJson.length > 0)) || Boolean(current.valueText?.trim()) || current.valueNumber != null || Boolean(current.valueDatetime?.trim()) || Boolean(current.targetNodeId?.trim()))) continue;
          if (current) tx.delete(schema.knowledgeFieldValues).where(and(eq(schema.knowledgeFieldValues.nodeId, rootId), eq(schema.knowledgeFieldValues.fieldId, fieldId))).run();
          actualAction = "append";
        }
        const field = tx.select().from(schema.knowledgeFields).where(eq(schema.knowledgeFields.id, fieldId)).get();
        if (field?.fieldType === "options") {
          const options = (field.optionsJson && typeof field.optionsJson === "object" && !Array.isArray(field.optionsJson) ? field.optionsJson : {}) as Record<string, unknown>;
          const existing = Array.isArray(options.values) ? options.values : [];
          const merged = [...existing];
          for (const choice of Array.isArray(value) ? value : [value]) if (!merged.includes(choice)) merged.push(choice);
          tx.update(schema.knowledgeFields).set({ optionsJson: { ...options, values: merged } }).where(eq(schema.knowledgeFields.id, fieldId)).run();
        }
        tx.insert(schema.knowledgeFieldValues).values({ nodeId: rootId, fieldId, valueJson: value, valueText: Array.isArray(value) ? value.join("; ") : value, updatedAt: now, dirty: true }).run();
        relations.push({ tableName: "knowledge_field_values", entityId: `${rootId}:${fieldId}`, payload: { node_id: rootId, field_id: fieldId, value } });
      }
      for (const relation of relations) {
        if (membershipForCreate) tx.insert(schema.docsScopeMembership).values({ authScope: authScope!, scopeKey: localScopeKey!, scopeId: membershipForCreate.scopeId, projectId: membershipForCreate.projectId, tableName: relation.tableName, entityKey: relation.entityId, state: "active", access: membershipForCreate.access, readOnly: membershipForCreate.readOnly, updatedAt: now }).onConflictDoNothing().run();
        if (token) {
          tx.insert(schema.outbox).values({ ...outboxValues(rootNode), opId: randomId(), tableName: relation.tableName, action: relation.tableName === "knowledge_node_supertags" ? "create" : "update", entityId: relation.entityId, payload: JSON.stringify(relation.payload) }).run();
          if (authScope && inheritedWorkspaceId) queuedClipMutation = true;
        }
      }
      if (input.operation) {
        if (input.dedupe) durableResultJson = JSON.stringify({ ...input.operation.result, action: actualAction,
          changed_node_id: actualAction === "duplicate_skip" ? null : rootId,
          changed_node_title: actualAction === "duplicate_skip" ? null : rootNode.title,
          open_node_id: rootId, open_node_title: rootNode.title });
        tx
          .update(schema.pendingClipIngests)
          .set({
            status: "local_succeeded",
            resultJson: durableResultJson,
            errorJson: null,
            lastError: null,
            terminalAt: now,
            updatedAt: now,
          })
          .where(
            and(
              eq(schema.pendingClipIngests.id, input.operation.id),
              eq(
                schema.pendingClipIngests.operationKey,
                input.operation.operationKey,
              ),
              eq(
                schema.pendingClipIngests.authScope,
                input.operation.authScope,
              ),
              eq(schema.pendingClipIngests.status, "local_pending"),
              eq(schema.pendingClipIngests.delivery, "local"),
            ),
          )
          .run();
      }
    });
  });

  // ClipIngest creates its Docs outbox rows inside the same SQLite
  // transaction rather than through enqueueOutbox. Wake an in-flight sync
  // after the transaction commits so the durable rows join its trailing run.
  if (queuedClipMutation && !replayNodeId) notifyMutationQueued(authScope);

  if (replayNodeId) {
    const replayNode = await getNodeRow(replayNodeId);
    if (!replayNode) {
      throw new Error("ClipIngest operation receiptの保存ノードが見つかりません");
    }
    return toNode(replayNode);
  }
  return input.dedupe ? { ...rootNode, clipIngestAction: actualAction } : rootNode;
}

// ---------- Docs apply / reconcile (InWriter: 同期・1トランザクション) ----------
//
// 各 `xxxInWriter(w, tx, ...)` は coordinator の write unit 内で開いた
// `db.transaction` の `tx` だけを使う同期関数。token 読取などの非同期処理は
// 呼び出し側 (export wrapper) が `resolveDocsPreservationAuthScope()` で
// 先に済ませ、`authScope` 引数として渡す。

/** token から現在の認証スコープを解決する（SecureStore読取のため非同期・writer外）。 */
async function resolveDocsPreservationAuthScope(): Promise<string | null> {
  const token = await getToken();
  return token && typeof getTokenAuthScope === "function"
    ? getTokenAuthScope(token)
    : null;
}

/**
 * 大量行を DOCS_APPLY_CHUNK_SIZE ごとの独立 write unit で適用する。
 * 数万行を 1 つの同期 transaction にすると JS thread を占有するため、
 * 従来のチャンク境界（イベントループへ yield）を維持する。
 */
async function runDocsApplyChunks<T>(
  rows: readonly T[],
  run: typeof runBackgroundSqliteWrite,
  apply: (w: SqliteWriter, tx: SqliteHandle, chunk: T[]) => void,
): Promise<void> {
  for (let index = 0; index < rows.length; index += DOCS_APPLY_CHUNK_SIZE) {
    const chunk = rows.slice(index, index + DOCS_APPLY_CHUNK_SIZE);
    await run((w) => getDb().transaction((tx) => apply(w, tx, chunk)));
    if (index + DOCS_APPLY_CHUNK_SIZE < rows.length) {
      await new Promise((resolve) => setTimeout(resolve, 0));
    }
  }
}

export function applyDocsNodeTombstonesInWriter(
  w: SqliteWriter,
  tx: SqliteHandle,
  tombstones: Array<{ id: string; deleted_at?: string | null }>,
  authScope: string | null,
): void {
  assertActiveWriter(w);
  if (!tombstones.length) return;
  // ハード削除の tombstone はローカルから物理削除する（アーカイブは通常行で来る）。
  const sets = loadDocsPreservationSetsInWriter(w, tx, "knowledge_nodes", authScope);
  for (const t of tombstones) {
    if (
      preserveDocsRowInWriter(w, tx, sets, authScope, "knowledge_nodes", t.id, {
        id: t.id,
        deleted: true,
        deleted_at: t.deleted_at ?? null,
      })
    ) {
      continue;
    }
    tx.delete(schema.knowledgeNodes)
      .where(eq(schema.knowledgeNodes.id, t.id))
      .run();
  }
}

export async function applyDocsNodeTombstones(
  tombstones: Array<{ id: string; deleted_at?: string | null }>,
): Promise<void> {
  if (!tombstones.length) return;
  const authScope = await resolveDocsPreservationAuthScope();
  await runDocsApplyChunks(tombstones, runBackgroundSqliteWrite, (w, tx, chunk) =>
    applyDocsNodeTombstonesInWriter(w, tx, chunk, authScope),
  );
}

export function reconcileDocsNodesWithServerInWriter(
  w: SqliteWriter,
  tx: SqliteHandle,
  authoritativeIds: string[] | undefined,
  workspaceId: string | undefined,
  authScope: string | null,
): void {
  assertActiveWriter(w);
  // undefined は旧server互換のためno-op。[] は有効な「server node 0件」。
  if (!authoritativeIds || !workspaceId) return;
  const serverIds = new Set(authoritativeIds);
  const localRows = tx
    .select({
      id: schema.knowledgeNodes.id,
      parentId: schema.knowledgeNodes.parentId,
      dirty: schema.knowledgeNodes.dirty,
    })
    .from(schema.knowledgeNodes)
    .where(eq(schema.knowledgeNodes.workspaceId, workspaceId))
    .all();
  const staleRows = localRows.filter((row) => !serverIds.has(row.id));
  if (!staleRows.length) return;

  // 17k件規模でもN+1にしない。dirty/outboxをtable単位で一括取得してSet照合する。
  const dirtyTags = tx
    .select({ nodeId: schema.knowledgeNodeSupertags.nodeId })
    .from(schema.knowledgeNodeSupertags)
    .where(eq(schema.knowledgeNodeSupertags.dirty, true))
    .all();
  const dirtyFields = tx
    .select({ nodeId: schema.knowledgeFieldValues.nodeId })
    .from(schema.knowledgeFieldValues)
    .where(eq(schema.knowledgeFieldValues.dirty, true))
    .all();
  const pendingOutbox = tx
    .select({ tableName: schema.outbox.tableName, entityId: schema.outbox.entityId })
    .from(schema.outbox)
    .all();
  const dirtyRelationNodeIds = new Set([
    ...dirtyTags.map((row) => row.nodeId),
    ...dirtyFields.map((row) => row.nodeId),
  ]);
  const nodeOutboxIds = new Set(
    pendingOutbox
      .filter((row) => row.tableName === "knowledge_nodes")
      .map((row) => row.entityId),
  );
  const relationOutboxNodeIds = new Set(
    pendingOutbox
      .filter((row) =>
        row.tableName === "knowledge_node_supertags"
        || row.tableName === "knowledge_field_values",
      )
      .map((row) => row.entityId.split(":", 1)[0]),
  );

  const directlyProtected = new Set<string>();
  for (const row of staleRows) {
    const deletedPayload = {
      id: row.id,
      deleted: true,
      authoritative_scope_id: workspaceId,
    };
    if (nodeOutboxIds.has(row.id)) {
      directlyProtected.add(row.id);
      recordOutboxServerSnapshotInWriter(
        w,
        tx,
        authScope,
        "knowledge_nodes",
        row.id,
        deletedPayload,
      );
      continue;
    }
    if (
      row.dirty ||
      dirtyRelationNodeIds.has(row.id) ||
      relationOutboxNodeIds.has(row.id)
    ) {
      directlyProtected.add(row.id);
      saveLocalDocsServerSnapshotInWriter(w, tx, "knowledge_nodes", row.id, {
        ...deletedPayload,
        preserved_for_dirty_relation: true,
      });
    }
  }

  const protectedIds = expandProtectedDocsNodeAncestors(
    staleRows,
    directlyProtected,
  );
  // A revoked scope must not remain editable while its dirty/outbox snapshot
  // is waiting for a server-side conflict response.  Keep the row and outbox
  // for recovery, but flip the local ACL guard to read-only first.
  const protectedIdList = [...protectedIds];
  if (protectedIdList.length) advanceDocsPermissionReadEpoch();
  for (let offset = 0; offset < protectedIdList.length; offset += 500) {
    const ids = protectedIdList.slice(offset, offset + 500);
    tx.update(schema.knowledgeNodes)
      .set({ access: "read", readOnly: true })
      .where(inArray(schema.knowledgeNodes.id, ids))
      .run();
    advanceDocsPermissionReadEpoch();
  }
  for (const id of protectedIds) {
    if (directlyProtected.has(id)) continue;
    saveLocalDocsServerSnapshotInWriter(w, tx, "knowledge_nodes", id, {
      id,
      deleted: true,
      authoritative_scope_id: workspaceId,
      preserved_as_dirty_ancestor: true,
    });
  }

  const deletableIds = docsNodeDeletionIds(staleRows, protectedIds);
  // SQLite schemaにFK cascadeがないため、関連rowも先に明示削除する。
  // parameter上限を超えないよう、node ID集合は500件ずつ処理する。
  for (let offset = 0; offset < deletableIds.length; offset += 500) {
    const ids = deletableIds.slice(offset, offset + 500);
    tx.delete(schema.knowledgeNodeSupertags)
      .where(inArray(schema.knowledgeNodeSupertags.nodeId, ids))
      .run();
    tx.delete(schema.knowledgeFieldValues)
      .where(inArray(schema.knowledgeFieldValues.nodeId, ids))
      .run();
    tx.delete(schema.knowledgeNodePlacements)
      .where(
        or(
          inArray(schema.knowledgeNodePlacements.nodeId, ids),
          inArray(schema.knowledgeNodePlacements.parentNodeId, ids),
        ),
      )
      .run();
    tx.delete(schema.knowledgeEdges)
      .where(
        or(
          inArray(schema.knowledgeEdges.sourceNodeId, ids),
          inArray(schema.knowledgeEdges.targetNodeId, ids),
        ),
      )
      .run();
    tx.delete(schema.knowledgeNodes)
      .where(inArray(schema.knowledgeNodes.id, ids))
      .run();
  }
}

export async function reconcileDocsNodesWithServer(
  authoritativeIds: string[] | undefined,
  workspaceId: string | undefined,
): Promise<void> {
  if (!authoritativeIds || !workspaceId) return;
  const authScope = await resolveDocsPreservationAuthScope();
  await runBackgroundSqliteWrite((w) =>
    getDb().transaction((tx) =>
      reconcileDocsNodesWithServerInWriter(w, tx, authoritativeIds, workspaceId, authScope),
    ),
  );
}

export function applyRemoteDocsSupertagsInWriter(
  w: SqliteWriter,
  tx: SqliteHandle,
  rows: DocsSupertag[],
  authScope: string | null,
  options: { force?: boolean } = {},
): void {
  assertActiveWriter(w);
  if (!rows.length) return;
  const now = new Date().toISOString();
  const sets = options.force
    ? null
    : loadDocsPreservationSetsInWriter(w, tx, "knowledge_supertags", authScope);
  for (const s of rows) {
    if (
      sets
      && preserveDocsRowInWriter(w, tx, sets, authScope, "knowledge_supertags", s.id, s)
    ) {
      continue;
    }
    const values = {
      id: s.id,
      workspaceId: s.workspace_id ?? null,
      parentSupertagId: s.parent_supertag_id ?? null,
      systemKey: s.system_key ?? null,
      definitionRole: s.definition_role ?? "label",
      name: s.name ?? "",
      baseType: s.base_type ?? null,
      description: s.description ?? null,
      icon: s.icon ?? null,
      color: s.color ?? null,
      templateJson: (s.template_json as unknown) ?? null,
      pinnedFieldIds: (s.pinned_field_ids as unknown) ?? [],
      configJson: (s.config_json as unknown) ?? null,
      titleTemplate: s.title_template ?? null,
      aiInstructions: s.ai_instructions ?? null,
      createdAt: s.created_at ?? now,
      updatedAt: s.updated_at ?? now,
      serverUpdatedAt: s.updated_at ?? now,
      dirty: false,
      conflictPayload: null,
    };
    tx.insert(schema.knowledgeSupertags)
      .values(values)
      .onConflictDoUpdate({
        target: schema.knowledgeSupertags.id,
        set: {
          workspaceId: values.workspaceId,
          parentSupertagId: values.parentSupertagId,
          systemKey: values.systemKey,
          definitionRole: values.definitionRole,
          name: values.name,
          baseType: values.baseType,
          description: values.description,
          icon: values.icon,
          color: values.color,
          templateJson: values.templateJson,
          pinnedFieldIds: values.pinnedFieldIds,
          configJson: values.configJson,
          titleTemplate: values.titleTemplate,
          aiInstructions: values.aiInstructions,
          updatedAt: values.updatedAt,
          serverUpdatedAt: values.serverUpdatedAt,
          dirty: values.dirty,
          conflictPayload: values.conflictPayload,
        },
      })
      .run();
  }
}

export async function applyRemoteDocsSupertags(
  rows: DocsSupertag[],
  options: { force?: boolean } = {},
): Promise<void> {
  if (!rows.length) return;
  const authScope = options.force ? null : await resolveDocsPreservationAuthScope();
  await runDocsApplyChunks(rows, runBackgroundSqliteWrite, (w, tx, chunk) =>
    applyRemoteDocsSupertagsInWriter(w, tx, chunk, authScope, options),
  );
}

export function reconcileDocsSupertagsWithServerInWriter(
  w: SqliteWriter,
  tx: SqliteHandle,
  authoritativeIds: string[] | undefined,
  workspaceId: string | undefined,
  authScope: string | null,
): void {
  assertActiveWriter(w);
  if (!authoritativeIds || !workspaceId) return;
  const serverIds = new Set(authoritativeIds);
  const localRows = tx
    .select({
      id: schema.knowledgeSupertags.id,
      dirty: schema.knowledgeSupertags.dirty,
    })
    .from(schema.knowledgeSupertags)
    .where(eq(schema.knowledgeSupertags.workspaceId, workspaceId))
    .all();
  const staleRows = localRows.filter((row) => !serverIds.has(row.id));
  const sets = loadDocsPreservationSetsInWriter(w, tx, "knowledge_supertags", authScope);
  const deletableIds: string[] = [];
  for (const row of staleRows) {
    if (sets.outbox.has(row.id) || row.dirty) {
      preserveDocsRowInWriter(w, tx, sets, authScope, "knowledge_supertags", row.id, {
        id: row.id,
        deleted: true,
        authoritative_scope_id: workspaceId,
      });
      continue;
    }
    deletableIds.push(row.id);
  }
  for (let offset = 0; offset < deletableIds.length; offset += 500) {
    const ids = deletableIds.slice(offset, offset + 500);
    tx.delete(schema.knowledgeNodeSupertags)
      .where(inArray(schema.knowledgeNodeSupertags.supertagId, ids))
      .run();
    tx.delete(schema.knowledgeSupertagFields)
      .where(inArray(schema.knowledgeSupertagFields.supertagId, ids))
      .run();
    tx.delete(schema.knowledgeSupertags)
      .where(inArray(schema.knowledgeSupertags.id, ids))
      .run();
  }
}

export async function reconcileDocsSupertagsWithServer(
  authoritativeIds: string[] | undefined,
  workspaceId: string | undefined,
): Promise<void> {
  if (!authoritativeIds || !workspaceId) return;
  const authScope = await resolveDocsPreservationAuthScope();
  await runBackgroundSqliteWrite((w) =>
    getDb().transaction((tx) =>
      reconcileDocsSupertagsWithServerInWriter(w, tx, authoritativeIds, workspaceId, authScope),
    ),
  );
}

export function applyRemoteDocsFieldsInWriter(
  w: SqliteWriter,
  tx: SqliteHandle,
  rows: DocsField[],
): void {
  assertActiveWriter(w);
  if (!rows.length) return;
  const now = new Date().toISOString();
  for (const f of rows) {
    const values = {
      id: f.id,
      workspaceId: f.workspace_id ?? null,
      supertagId: f.supertag_id ?? null,
      systemKey: f.system_key ?? null,
      name: f.name ?? "",
      fieldType: f.field_type ?? "text",
      required: Boolean(f.required),
      optionsJson: (f.options_json as unknown) ?? null,
      defaultValueJson: (f.default_value_json as unknown) ?? null,
      sortOrder: f.sort_order ?? null,
      createdAt: f.created_at ?? now,
      updatedAt: f.updated_at ?? now,
    };
    tx.insert(schema.knowledgeFields)
      .values(values)
      .onConflictDoUpdate({
        target: schema.knowledgeFields.id,
        set: {
          workspaceId: values.workspaceId,
          supertagId: values.supertagId,
          systemKey: values.systemKey,
          name: values.name,
          fieldType: values.fieldType,
          required: values.required,
          optionsJson: values.optionsJson,
          defaultValueJson: values.defaultValueJson,
          sortOrder: values.sortOrder,
          updatedAt: values.updatedAt,
        },
      })
      .run();
  }
}

export async function applyRemoteDocsFields(rows: DocsField[]): Promise<void> {
  if (!rows.length) return;
  await runDocsApplyChunks(rows, runBackgroundSqliteWrite, (w, tx, chunk) =>
    applyRemoteDocsFieldsInWriter(w, tx, chunk),
  );
}

export function reconcileDocsFieldsWithServerInWriter(
  w: SqliteWriter,
  tx: SqliteHandle,
  authoritativeIds: string[] | undefined,
  workspaceId: string | undefined,
): void {
  assertActiveWriter(w);
  if (!authoritativeIds || !workspaceId) return;
  const serverIds = new Set(authoritativeIds);
  const localRows = tx
    .select({ id: schema.knowledgeFields.id })
    .from(schema.knowledgeFields)
    .where(eq(schema.knowledgeFields.workspaceId, workspaceId))
    .all();
  const staleIds = localRows
    .filter((row) => !serverIds.has(row.id))
    .map((row) => row.id);
  for (let offset = 0; offset < staleIds.length; offset += 500) {
    const ids = staleIds.slice(offset, offset + 500);
    tx.delete(schema.knowledgeFieldValues)
      .where(inArray(schema.knowledgeFieldValues.fieldId, ids))
      .run();
    tx.delete(schema.knowledgeSupertagFields)
      .where(inArray(schema.knowledgeSupertagFields.fieldId, ids))
      .run();
    tx.delete(schema.knowledgeFields)
      .where(inArray(schema.knowledgeFields.id, ids))
      .run();
  }
}

export async function reconcileDocsFieldsWithServer(
  authoritativeIds: string[] | undefined,
  workspaceId: string | undefined,
): Promise<void> {
  if (!authoritativeIds || !workspaceId) return;
  await runBackgroundSqliteWrite((w) =>
    getDb().transaction((tx) =>
      reconcileDocsFieldsWithServerInWriter(w, tx, authoritativeIds, workspaceId),
    ),
  );
}

export function applyRemoteDocsSupertagFieldsInWriter(
  w: SqliteWriter,
  tx: SqliteHandle,
  rows: DocsSupertagField[],
  authoritativeIds?: string[],
): void {
  assertActiveWriter(w);
  for (const sf of rows) {
    tx.insert(schema.knowledgeSupertagFields)
      .values({
        supertagId: sf.supertag_id,
        fieldId: sf.field_id,
        sortOrder: sf.sort_order ?? null,
        required: Boolean(sf.required),
        showInTemplate: Boolean(sf.show_in_template),
        optional: Boolean(sf.optional),
        createdAt: sf.created_at ?? null,
      })
      .onConflictDoUpdate({
        target: [
          schema.knowledgeSupertagFields.supertagId,
          schema.knowledgeSupertagFields.fieldId,
        ],
        set: {
          sortOrder: sf.sort_order ?? null,
          required: Boolean(sf.required),
          showInTemplate: Boolean(sf.show_in_template),
          optional: Boolean(sf.optional),
          createdAt: sf.created_at ?? null,
        },
      })
      .run();
  }
  if (authoritativeIds) {
    const authoritative = new Set(authoritativeIds);
    const local = tx.select().from(schema.knowledgeSupertagFields).all();
    const stale = local.filter(
      (row) => !authoritative.has(`${row.supertagId}:${row.fieldId}`),
    );
    for (const row of stale) {
      tx.delete(schema.knowledgeSupertagFields)
        .where(
          and(
            eq(schema.knowledgeSupertagFields.supertagId, row.supertagId),
            eq(schema.knowledgeSupertagFields.fieldId, row.fieldId),
          ),
        )
        .run();
    }
  }
}

export async function applyRemoteDocsSupertagFields(
  rows: DocsSupertagField[],
  authoritativeIds?: string[],
): Promise<void> {
  await runDocsApplyChunks(rows, runBackgroundSqliteWrite, (w, tx, chunk) =>
    applyRemoteDocsSupertagFieldsInWriter(w, tx, chunk),
  );
  if (authoritativeIds) {
    await runBackgroundSqliteWrite((w) =>
      getDb().transaction((tx) =>
        applyRemoteDocsSupertagFieldsInWriter(w, tx, [], authoritativeIds),
      ),
    );
  }
}

export function applyRemoteDocsNodeSupertagsInWriter(
  w: SqliteWriter,
  tx: SqliteHandle,
  rows: DocsNodeSupertag[],
  authoritativeIds: string[] | undefined,
  authScope: string | null,
  options: { force?: boolean } = {},
): void {
  assertActiveWriter(w);
  const sets = options.force
    ? null
    : loadDocsPreservationSetsInWriter(w, tx, "knowledge_node_supertags", authScope);
  for (const ns of rows) {
    const entityId = `${ns.node_id}:${ns.supertag_id}`;
    if (
      sets
      && preserveDocsRowInWriter(w, tx, sets, authScope, "knowledge_node_supertags", entityId, ns)
    ) {
      continue;
    }
    tx.insert(schema.knowledgeNodeSupertags)
      .values({
        nodeId: ns.node_id,
        supertagId: ns.supertag_id,
        createdAt: ns.created_at ?? null,
        updatedAt: ns.updated_at ?? ns.created_at ?? null,
        serverUpdatedAt: ns.updated_at ?? ns.created_at ?? null,
        dirty: false,
        conflictPayload: null,
        createdBy: ns.created_by ?? null,
      })
      .onConflictDoUpdate({
        target: [
          schema.knowledgeNodeSupertags.nodeId,
          schema.knowledgeNodeSupertags.supertagId,
        ],
        set: {
          createdAt: ns.created_at ?? null,
          updatedAt: ns.updated_at ?? ns.created_at ?? null,
          serverUpdatedAt: ns.updated_at ?? ns.created_at ?? null,
          dirty: false,
          conflictPayload: null,
          createdBy: ns.created_by ?? null,
        },
      })
      .run();
  }
  if (authoritativeIds) {
    const authoritative = new Set(authoritativeIds);
    const local = tx.select().from(schema.knowledgeNodeSupertags).all();
    const stale = local.filter(
      (row) => !authoritative.has(`${row.nodeId}:${row.supertagId}`),
    );
    const reconcileSets = loadDocsPreservationSetsInWriter(
      w,
      tx,
      "knowledge_node_supertags",
      authScope,
    );
    for (const row of stale) {
      const entityId = `${row.nodeId}:${row.supertagId}`;
      if (
        preserveDocsRowInWriter(
          w,
          tx,
          reconcileSets,
          authScope,
          "knowledge_node_supertags",
          entityId,
          { node_id: row.nodeId, supertag_id: row.supertagId, deleted: true },
        )
      ) {
        continue;
      }
      tx.delete(schema.knowledgeNodeSupertags)
        .where(
          and(
            eq(schema.knowledgeNodeSupertags.nodeId, row.nodeId),
            eq(schema.knowledgeNodeSupertags.supertagId, row.supertagId),
          ),
        )
        .run();
    }
  }
}

export async function applyRemoteDocsNodeSupertags(
  rows: DocsNodeSupertag[],
  authoritativeIds?: string[],
  options: { force?: boolean } = {},
): Promise<void> {
  const authScope = options.force && !authoritativeIds
    ? null
    : await resolveDocsPreservationAuthScope();
  await runDocsApplyChunks(rows, runBackgroundSqliteWrite, (w, tx, chunk) =>
    applyRemoteDocsNodeSupertagsInWriter(w, tx, chunk, undefined, authScope, options),
  );
  if (authoritativeIds) {
    await runBackgroundSqliteWrite((w) =>
      getDb().transaction((tx) =>
        applyRemoteDocsNodeSupertagsInWriter(w, tx, [], authoritativeIds, authScope, options),
      ),
    );
  }
}

export function applyRemoteDocsFieldValuesInWriter(
  w: SqliteWriter,
  tx: SqliteHandle,
  rows: DocsFieldValue[],
  authoritativeIds: string[] | undefined,
  authScope: string | null,
  options: { force?: boolean } = {},
): void {
  assertActiveWriter(w);
  const now = new Date().toISOString();
  const sets = options.force
    ? null
    : loadDocsPreservationSetsInWriter(w, tx, "knowledge_field_values", authScope);
  for (const v of rows) {
    const entityId = `${v.node_id}:${v.field_id}`;
    if (
      sets
      && preserveDocsRowInWriter(w, tx, sets, authScope, "knowledge_field_values", entityId, v)
    ) {
      continue;
    }
    tx.insert(schema.knowledgeFieldValues)
      .values({
        nodeId: v.node_id,
        fieldId: v.field_id,
        valueJson: (v.value_json as unknown) ?? null,
        valueText: v.value_text ?? null,
        valueNumber: v.value_number ?? null,
        valueDatetime: v.value_datetime ?? null,
        targetNodeId: v.target_node_id ?? null,
        updatedAt: v.updated_at ?? now,
        serverUpdatedAt: v.updated_at ?? now,
        dirty: false,
        conflictPayload: null,
        updatedBy: v.updated_by ?? null,
      })
      .onConflictDoUpdate({
        target: [
          schema.knowledgeFieldValues.nodeId,
          schema.knowledgeFieldValues.fieldId,
        ],
        set: {
          valueJson: (v.value_json as unknown) ?? null,
          valueText: v.value_text ?? null,
          valueNumber: v.value_number ?? null,
          valueDatetime: v.value_datetime ?? null,
          targetNodeId: v.target_node_id ?? null,
          updatedAt: v.updated_at ?? now,
          serverUpdatedAt: v.updated_at ?? now,
          dirty: false,
          conflictPayload: null,
          updatedBy: v.updated_by ?? null,
        },
      })
      .run();
  }
  if (authoritativeIds) {
    // サーバ権威セットに無い行（Web 等でクリア済み）をローカルから削除する。
    const authoritative = new Set(authoritativeIds);
    const local = tx
      .select({
        nodeId: schema.knowledgeFieldValues.nodeId,
        fieldId: schema.knowledgeFieldValues.fieldId,
      })
      .from(schema.knowledgeFieldValues)
      .all();
    const stale = local.filter(
      (row) => !authoritative.has(`${row.nodeId}:${row.fieldId}`),
    );
    const reconcileSets = loadDocsPreservationSetsInWriter(
      w,
      tx,
      "knowledge_field_values",
      authScope,
    );
    for (const row of stale) {
      const entityId = `${row.nodeId}:${row.fieldId}`;
      if (
        preserveDocsRowInWriter(
          w,
          tx,
          reconcileSets,
          authScope,
          "knowledge_field_values",
          entityId,
          { node_id: row.nodeId, field_id: row.fieldId, deleted: true },
        )
      ) {
        continue;
      }
      tx.delete(schema.knowledgeFieldValues)
        .where(
          and(
            eq(schema.knowledgeFieldValues.nodeId, row.nodeId),
            eq(schema.knowledgeFieldValues.fieldId, row.fieldId),
          ),
        )
        .run();
    }
  }
}

export async function applyRemoteDocsFieldValues(
  rows: DocsFieldValue[],
  authoritativeIds?: string[],
  options: { force?: boolean } = {},
): Promise<void> {
  const authScope = options.force && !authoritativeIds
    ? null
    : await resolveDocsPreservationAuthScope();
  await runDocsApplyChunks(rows, runBackgroundSqliteWrite, (w, tx, chunk) =>
    applyRemoteDocsFieldValuesInWriter(w, tx, chunk, undefined, authScope, options),
  );
  if (authoritativeIds) {
    await runBackgroundSqliteWrite((w) =>
      getDb().transaction((tx) =>
        applyRemoteDocsFieldValuesInWriter(w, tx, [], authoritativeIds, authScope, options),
      ),
    );
  }
}

/** push 応答が deleted=true の field_value をローカルから物理削除する。 */
export function deleteLocalDocsFieldValueInWriter(
  w: SqliteWriter,
  tx: SqliteHandle,
  nodeId: string,
  fieldId: string,
): void {
  assertActiveWriter(w);
  tx.delete(schema.knowledgeFieldValues)
    .where(
      and(
        eq(schema.knowledgeFieldValues.nodeId, nodeId),
        eq(schema.knowledgeFieldValues.fieldId, fieldId),
      ),
    )
    .run();
}

export async function deleteLocalDocsFieldValue(
  nodeId: string,
  fieldId: string,
): Promise<void> {
  await runBackgroundSqliteWrite((w) =>
    getDb().transaction((tx) =>
      deleteLocalDocsFieldValueInWriter(w, tx, nodeId, fieldId),
    ),
  );
}

/** push 応答が deleted=true の node_supertag をローカルから物理削除する。 */
export function deleteLocalDocsNodeSupertagInWriter(
  w: SqliteWriter,
  tx: SqliteHandle,
  nodeId: string,
  supertagId: string,
): void {
  assertActiveWriter(w);
  tx.delete(schema.knowledgeNodeSupertags)
    .where(
      and(
        eq(schema.knowledgeNodeSupertags.nodeId, nodeId),
        eq(schema.knowledgeNodeSupertags.supertagId, supertagId),
      ),
    )
    .run();
}

export async function deleteLocalDocsNodeSupertag(
  nodeId: string,
  supertagId: string,
): Promise<void> {
  await runBackgroundSqliteWrite((w) =>
    getDb().transaction((tx) =>
      deleteLocalDocsNodeSupertagInWriter(w, tx, nodeId, supertagId),
    ),
  );
}

export function applyRemoteDocsPlacementsInWriter(
  w: SqliteWriter,
  tx: SqliteHandle,
  rows: DocsNodePlacement[],
  authoritativeIds?: string[],
): void {
  assertActiveWriter(w);
  for (const p of rows) {
    tx.insert(schema.knowledgeNodePlacements)
      .values({
        id: p.id,
        nodeId: p.node_id,
        parentNodeId: p.parent_node_id,
        sortOrder: p.sort_order ?? null,
        collapsed: Boolean(p.collapsed),
        createdBy: p.created_by ?? null,
        createdAt: p.created_at ?? null,
      })
      .onConflictDoUpdate({
        target: schema.knowledgeNodePlacements.id,
        set: {
          nodeId: p.node_id,
          parentNodeId: p.parent_node_id,
          sortOrder: p.sort_order ?? null,
          collapsed: Boolean(p.collapsed),
          createdBy: p.created_by ?? null,
          createdAt: p.created_at ?? null,
        },
      })
      .run();
  }
  if (authoritativeIds) {
    const authoritative = new Set(authoritativeIds);
    const local = tx
      .select({ id: schema.knowledgeNodePlacements.id })
      .from(schema.knowledgeNodePlacements)
      .all();
    const missing = local
      .map((row) => row.id)
      .filter((id) => !authoritative.has(id));
    if (missing.length) {
      tx.delete(schema.knowledgeNodePlacements)
        .where(inArray(schema.knowledgeNodePlacements.id, missing))
        .run();
    }
  }
}

export async function applyRemoteDocsPlacements(
  rows: DocsNodePlacement[],
  authoritativeIds?: string[],
): Promise<void> {
  await runDocsApplyChunks(rows, runBackgroundSqliteWrite, (w, tx, chunk) =>
    applyRemoteDocsPlacementsInWriter(w, tx, chunk),
  );
  if (authoritativeIds) {
    await runBackgroundSqliteWrite((w) =>
      getDb().transaction((tx) =>
        applyRemoteDocsPlacementsInWriter(w, tx, [], authoritativeIds),
      ),
    );
  }
}

export function applyRemoteDocsEdgesInWriter(
  w: SqliteWriter,
  tx: SqliteHandle,
  rows: DocsEdge[],
  authoritativeIds?: string[],
): void {
  assertActiveWriter(w);
  for (const e of rows) {
    tx.insert(schema.knowledgeEdges)
      .values({
        id: e.id,
        sourceNodeId: e.source_node_id,
        targetNodeId: e.target_node_id,
        relationType: e.relation_type ?? null,
        confidence: e.confidence ?? null,
        createdBy: e.created_by ?? null,
        createdAt: e.created_at ?? null,
      })
      .onConflictDoUpdate({
        target: schema.knowledgeEdges.id,
        set: {
          sourceNodeId: e.source_node_id,
          targetNodeId: e.target_node_id,
          relationType: e.relation_type ?? null,
          confidence: e.confidence ?? null,
          createdBy: e.created_by ?? null,
          createdAt: e.created_at ?? null,
        },
      })
      .run();
  }
  if (authoritativeIds) {
    const authoritative = new Set(authoritativeIds);
    const local = tx
      .select({ id: schema.knowledgeEdges.id })
      .from(schema.knowledgeEdges)
      .all();
    const missing = local
      .map((row) => row.id)
      .filter((id) => !authoritative.has(id));
    if (missing.length) {
      tx.delete(schema.knowledgeEdges)
        .where(inArray(schema.knowledgeEdges.id, missing))
        .run();
    }
  }
}

export async function applyRemoteDocsEdges(
  rows: DocsEdge[],
  authoritativeIds?: string[],
): Promise<void> {
  await runDocsApplyChunks(rows, runBackgroundSqliteWrite, (w, tx, chunk) =>
    applyRemoteDocsEdgesInWriter(w, tx, chunk),
  );
  if (authoritativeIds) {
    await runBackgroundSqliteWrite((w) =>
      getDb().transaction((tx) =>
        applyRemoteDocsEdgesInWriter(w, tx, [], authoritativeIds),
      ),
    );
  }
}

// ---------- 書き込みヘルパ（ローカル反映 + outbox） ----------

async function hasToken(): Promise<boolean> {
  return Boolean(await getToken());
}

/** Wake only the actor stored with the completed, sendable operation. */
async function notifyQueuedDocsMutation(opId: string): Promise<void> {
  const authScope = await runForegroundSqliteWrite(() => getOutboxMutationWakeScope(opId));
  if (authScope) notifyMutationQueued(authScope);
}

/** 兄弟末尾の次の sort_order を返す（parentId=null はトップレベル）。 */
async function nextSortOrder(parentId: string | null): Promise<number> {
  const db = getDb();
  const rows = parentId
    ? await db
        .select({ sortOrder: schema.knowledgeNodes.sortOrder })
        .from(schema.knowledgeNodes)
        .where(eq(schema.knowledgeNodes.parentId, parentId))
    : await db
        .select({ sortOrder: schema.knowledgeNodes.sortOrder })
        .from(schema.knowledgeNodes)
        .where(isNull(schema.knowledgeNodes.parentId));
  let max = 0;
  for (const row of rows) {
    if (typeof row.sortOrder === "number" && row.sortOrder > max) {
      max = row.sortOrder;
    }
  }
  return max + 1;
}

async function getNodeRow(id: string): Promise<DbNode | null> {
  const db = getDb();
  const rows = await db
    .select()
    .from(schema.knowledgeNodes)
    .where(eq(schema.knowledgeNodes.id, id));
  return rows[0] ?? null;
}

// The Expo Drizzle adapter executes its Promise-shaped reads synchronously.
// Do not block the JS input/event queue behind a background native SQLite write
// when preparing a new sibling, taking an edit's CAS snapshot, or reading its result.
// The in-transaction latest read deliberately keeps the existing atomic unit.
async function getNodeRowAsync(id: string): Promise<DbNode | null> {
  const native = typeof getSqlite === "function" ? getSqlite() : undefined;
  if (typeof native?.getFirstAsync !== "function") return getNodeRow(id);
  const query = getDb().select().from(schema.knowledgeNodes)
    .where(eq(schema.knowledgeNodes.id, id)).limit(1).toSQL();
  const raw = await native.getFirstAsync<Record<string, unknown>>(query.sql, query.params as SQLiteBindParams);
  if (!raw) return null;
  const row: Record<string, unknown> = {};
  for (const [key, column] of Object.entries(drizzleOrm.getTableColumns(schema.knowledgeNodes))) {
    const value = raw[column.name];
    row[key] = value === null ? null : column.mapFromDriverValue(value);
  }
  return row as DbNode;
}

function assertDocsWritable(row: DbNode | null): void {
  if (!row) throw new Error("Docs node not found");
  if (row.readOnly === true || row.access === "read") {
    throw new Error("このDocsは読み取り専用です");
  }
}

function docsCompositeKey(value: Record<string, unknown>): string | null {
  return value.node_id != null && value.field_id != null
    ? `${String(value.node_id)}:${String(value.field_id)}`
    : value.node_id != null && value.supertag_id != null
      ? `${String(value.node_id)}:${String(value.supertag_id)}`
      : value.supertag_id != null && value.field_id != null
        ? `${String(value.supertag_id)}:${String(value.field_id)}`
      : value.id == null
        ? null
        : String(value.id);
}

function docsScopeKeyForRow(
  row: { workspaceId?: string | null; projectId?: string | null } | null | undefined,
): string | null {
  if (!row?.workspaceId) return null;
  return `${row.workspaceId}|project:${row.projectId ?? ""}`;
}

type DocsScopeSetEntry = {
  workspace_id: string;
  project_id?: string | null;
  source?: string;
  access?: string;
  read_only?: boolean;
};

const DOCS_SCOPE_TABLE_NAMES = [
  "knowledge_nodes",
  "knowledge_supertags",
  "knowledge_node_supertags",
  "knowledge_supertag_fields",
  "knowledge_fields",
  "knowledge_field_values",
  "knowledge_node_placements",
  "knowledge_edges",
] as const;

function docsScopeKeyFromEntry(scope: DocsScopeSetEntry): string {
  return `${scope.workspace_id}|project:${scope.project_id ?? ""}`;
}

function docsTxRows(query: any): any[] | null {
  if (typeof query?.all !== "function") {
    if (typeof query?.get === "function") {
      try {
        const row = query.get();
        return row == null ? [] : [row];
      } catch {
        return null;
      }
    }
    return null;
  }
  try {
    return query.all() as any[];
  } catch {
    return null;
  }
}

function deleteDocsLiveRowTx(tx: any, table: string, key: string): void {
  if (table === "knowledge_nodes") {
    tx.delete(schema.knowledgeNodes).where(eq(schema.knowledgeNodes.id, key)).run();
  } else if (table === "knowledge_supertags") {
    tx.delete(schema.knowledgeSupertags).where(eq(schema.knowledgeSupertags.id, key)).run();
  } else if (table === "knowledge_fields") {
    tx.delete(schema.knowledgeFields).where(eq(schema.knowledgeFields.id, key)).run();
  } else if (table === "knowledge_node_supertags") {
    const [nodeId, supertagId] = key.split(":", 2);
    tx.delete(schema.knowledgeNodeSupertags)
      .where(and(eq(schema.knowledgeNodeSupertags.nodeId, nodeId), eq(schema.knowledgeNodeSupertags.supertagId, supertagId)))
      .run();
  } else if (table === "knowledge_supertag_fields") {
    const [supertagId, fieldId] = key.split(":", 2);
    tx.delete(schema.knowledgeSupertagFields)
      .where(and(eq(schema.knowledgeSupertagFields.supertagId, supertagId), eq(schema.knowledgeSupertagFields.fieldId, fieldId)))
      .run();
  } else if (table === "knowledge_field_values") {
    const [nodeId, fieldId] = key.split(":", 2);
    tx.delete(schema.knowledgeFieldValues)
      .where(and(eq(schema.knowledgeFieldValues.nodeId, nodeId), eq(schema.knowledgeFieldValues.fieldId, fieldId)))
      .run();
  } else if (table === "knowledge_node_placements") {
    tx.delete(schema.knowledgeNodePlacements).where(eq(schema.knowledgeNodePlacements.id, key)).run();
  } else if (table === "knowledge_edges") {
    tx.delete(schema.knowledgeEdges).where(eq(schema.knowledgeEdges.id, key)).run();
  }
}

/**
 * Apply one scope revoke/downgrade from a transaction snapshot.  This helper
 * is intentionally synchronous: Expo's SQLite transaction exposes `.all()`
 * reads, allowing the ACL, membership, outbox and live-row decisions to share
 * the same snapshot as the root promotion.
 */
function quarantineDocsScopeTx(
  tx: any,
  authScope: string,
  scope: DocsScopeSetEntry,
  mode: "revoke" | "downgrade",
  now: string,
): void {
  if (!schema.docsScopeMembership || typeof tx.select !== "function") return;
  advanceDocsPermissionReadEpoch();
  const scopeKey = docsScopeKeyFromEntry(scope);
  const membershipRows = docsTxRows(
    tx.select()
      .from(schema.docsScopeMembership)
      .where(and(
        eq(schema.docsScopeMembership.authScope, authScope),
        eq(schema.docsScopeMembership.scopeKey, scopeKey),
      )),
  );
  const allMembershipRows = docsTxRows(
    tx.select()
      .from(schema.docsScopeMembership)
      .where(eq(schema.docsScopeMembership.authScope, authScope)),
  );
  const outboxRows = docsTxRows(
    tx.select({
      opId: schema.outbox.opId,
      tableName: schema.outbox.tableName,
      entityId: schema.outbox.entityId,
      docsScopeKey: schema.outbox.docsScopeKey,
    })
      .from(schema.outbox)
      .where(eq(schema.outbox.authScope, authScope)),
  );
  const dirtyNodes = docsTxRows(
    tx.select({ id: schema.knowledgeNodes.id })
      .from(schema.knowledgeNodes)
      .where(eq(schema.knowledgeNodes.dirty, true)),
  );
  const dirtySupertags = docsTxRows(
    tx.select({ id: schema.knowledgeSupertags.id })
      .from(schema.knowledgeSupertags)
      .where(eq(schema.knowledgeSupertags.dirty, true)),
  );
  const dirtyNodeSupertags = docsTxRows(
    tx.select({
      nodeId: schema.knowledgeNodeSupertags.nodeId,
      supertagId: schema.knowledgeNodeSupertags.supertagId,
    })
      .from(schema.knowledgeNodeSupertags)
      .where(eq(schema.knowledgeNodeSupertags.dirty, true)),
  );
  const dirtyFieldValues = docsTxRows(
    tx.select({
      nodeId: schema.knowledgeFieldValues.nodeId,
      fieldId: schema.knowledgeFieldValues.fieldId,
    })
      .from(schema.knowledgeFieldValues)
      .where(eq(schema.knowledgeFieldValues.dirty, true)),
  );
  // A rolling test double without synchronous reads cannot safely make a
  // scope decision; the normal async quarantine path remains available there.
  if (!membershipRows || !allMembershipRows || !outboxRows) return;
  const refs = new Map<string, number>();
  for (const row of allMembershipRows) {
    if (row.state === "deleted") continue;
    const key = `${row.tableName}:${row.entityKey}`;
    refs.set(key, (refs.get(key) ?? 0) + 1);
  }
  const scopedKeys = new Set(
    membershipRows
      .filter((row) => mode === "revoke" ? row.state !== "deleted" : row.state === "active")
      .map((row) => `${row.tableName}:${row.entityKey}`),
  );
  const scopedOutboxRows = outboxRows.filter((row) =>
    (DOCS_SCOPE_TABLE_NAMES as readonly string[]).includes(row.tableName)
    && row.docsScopeKey === scopeKey,
  );
  const dirtyKeys = new Set<string>();
  for (const row of dirtyNodes ?? []) dirtyKeys.add(`knowledge_nodes:${row.id}`);
  for (const row of dirtySupertags ?? []) dirtyKeys.add(`knowledge_supertags:${row.id}`);
  for (const row of dirtyNodeSupertags ?? []) dirtyKeys.add(`knowledge_node_supertags:${row.nodeId}:${row.supertagId}`);
  for (const row of dirtyFieldValues ?? []) dirtyKeys.add(`knowledge_field_values:${row.nodeId}:${row.fieldId}`);
  for (const compound of scopedKeys) {
    const separator = compound.indexOf(":");
    const table = compound.slice(0, separator);
    const key = compound.slice(separator + 1);
    const protectedRow = dirtyKeys.has(compound)
      || scopedOutboxRows.some((row) => `${row.tableName}:${row.entityId}` === compound);
    const hasOtherWritableMembership = allMembershipRows.some(
      (row) => row.tableName === table
        && row.entityKey === key
        && row.scopeKey !== scopeKey
        && row.state === "active"
        && row.readOnly !== true
        && row.access !== "read",
    );
    if (protectedRow) {
      if (mode === "downgrade" && table === "knowledge_nodes" && !hasOtherWritableMembership) {
        tx.update(schema.knowledgeNodes)
          .set({ access: "read", readOnly: true })
          .where(eq(schema.knowledgeNodes.id, key))
          .run();
      }
      tx.update(schema.docsScopeMembership)
        .set({ state: "blocked", updatedAt: now })
        .where(and(
          eq(schema.docsScopeMembership.authScope, authScope),
          eq(schema.docsScopeMembership.scopeKey, scopeKey),
          eq(schema.docsScopeMembership.tableName, table),
          eq(schema.docsScopeMembership.entityKey, key),
        ))
        .run();
      continue;
    }
    if (mode === "downgrade") {
      if (table === "knowledge_nodes" && !hasOtherWritableMembership) {
        tx.update(schema.knowledgeNodes)
          .set({ access: "read", readOnly: true })
          .where(eq(schema.knowledgeNodes.id, key))
          .run();
      }
      tx.update(schema.docsScopeMembership)
        .set({ state: "readonly", access: "read", readOnly: true, updatedAt: now })
        .where(and(
          eq(schema.docsScopeMembership.authScope, authScope),
          eq(schema.docsScopeMembership.scopeKey, scopeKey),
          eq(schema.docsScopeMembership.tableName, table),
          eq(schema.docsScopeMembership.entityKey, key),
        ))
        .run();
      continue;
    }
    tx.delete(schema.docsScopeMembership)
      .where(and(
        eq(schema.docsScopeMembership.authScope, authScope),
        eq(schema.docsScopeMembership.scopeKey, scopeKey),
        eq(schema.docsScopeMembership.tableName, table),
        eq(schema.docsScopeMembership.entityKey, key),
      ))
      .run();
    if ((refs.get(compound) ?? 0) > 1) continue;
    deleteDocsLiveRowTx(tx, table, key);
  }
  for (const row of scopedOutboxRows) {
    tx.update(schema.outbox)
      .set({
        retryCount: 5,
        lastError: `quarantine:scope_${mode === "revoke" ? "revoked" : "downgraded"}`,
        blockedReason: mode === "revoke" ? "docs_scope_revoked" : "docs_scope_downgraded",
        docsScopeKey: scopeKey,
      })
      .where(eq(schema.outbox.opId, row.opId))
      .run();
  }
}

function reconcileDocsScopeSetTx(
  tx: any,
  authScope: string,
  previousScopes: DocsScopeSetEntry[],
  newScopes: DocsScopeSetEntry[],
  now: string,
): void {
  const nextKeys = new Set(newScopes.map(docsScopeKeyFromEntry));
  for (const previous of previousScopes) {
    if (!nextKeys.has(docsScopeKeyFromEntry(previous))) {
      quarantineDocsScopeTx(tx, authScope, previous, "revoke", now);
    }
  }
  const previousByKey = new Map(previousScopes.map((scope) => [docsScopeKeyFromEntry(scope), scope]));
  for (const next of newScopes) {
    const previous = previousByKey.get(docsScopeKeyFromEntry(next));
    if (previous && !previous.read_only && next.read_only) {
      quarantineDocsScopeTx(tx, authScope, next, "downgrade", now);
    }
  }
}

/**
 * Atomically apply one fully validated staged Docs snapshot.  The sync engine
 * owns the run/cursor rows; this helper deliberately receives immutable staged
 * values so a failed promotion leaves both live rows and staging untouched.
 * Dirty/outbox rows are never overwritten, including force resyncs; the server
 * payload is retained as a conflict snapshot instead.
 */
async function promoteDocsSyncRunCompatibility(
  options: DocsSyncPromotionOptions,
): Promise<DocsSyncPromotionTelemetry> {
  const db = getDb();
  const now = new Date().toISOString();
  const tableNames = [
    "knowledge_nodes",
    "knowledge_supertags",
    "knowledge_node_supertags",
    "knowledge_supertag_fields",
    "knowledge_fields",
    "knowledge_field_values",
    "knowledge_node_placements",
    "knowledge_edges",
  ];
  const preservation = new Map<string, DocsPreservationSets>();
  const scopeKey = options.scopeKey
    ?? `${options.scopeId ?? "personal"}|project:${options.projectId ?? ""}`;
  for (const table of tableNames) {
    preservation.set(
      table,
      await loadDocsPreservationSets(table, options.authScope, scopeKey),
    );
  }
  const dirtyNodes = new Set(
    (
      await db
        .select({ id: schema.knowledgeNodes.id })
        .from(schema.knowledgeNodes)
        .where(eq(schema.knowledgeNodes.dirty, true))
    ).map((row) => row.id),
  );
  const dirtySupertags = new Set(
    (
      await db
        .select({ id: schema.knowledgeSupertags.id })
        .from(schema.knowledgeSupertags)
        .where(eq(schema.knowledgeSupertags.dirty, true))
    ).map((row) => row.id),
  );
  const dirtyNodeSupertags = new Set(
    (
      await db
        .select({
          nodeId: schema.knowledgeNodeSupertags.nodeId,
          supertagId: schema.knowledgeNodeSupertags.supertagId,
        })
        .from(schema.knowledgeNodeSupertags)
        .where(eq(schema.knowledgeNodeSupertags.dirty, true))
    ).map((row) => `${row.nodeId}:${row.supertagId}`),
  );
  const dirtyFieldValues = new Set(
    (
      await db
        .select({
          nodeId: schema.knowledgeFieldValues.nodeId,
          fieldId: schema.knowledgeFieldValues.fieldId,
        })
        .from(schema.knowledgeFieldValues)
        .where(eq(schema.knowledgeFieldValues.dirty, true))
    ).map((row) => `${row.nodeId}:${row.fieldId}`),
  );
  const isProtected = (table: string, key: string): boolean => {
    const sets = preservation.get(table);
    if (sets?.outbox.has(key)) return true;
    if (table === "knowledge_nodes" && dirtyNodes.has(key)) return true;
    if (table === "knowledge_supertags" && dirtySupertags.has(key)) return true;
    if (table === "knowledge_node_supertags" && dirtyNodeSupertags.has(key)) return true;
    if (table === "knowledge_field_values" && dirtyFieldValues.has(key)) return true;
    return Boolean(sets?.dirty.has(key));
  };
  // Do not materialize the complete staging table for production-sized
  // snapshots.  The compatibility `staged` path remains available to small
  // repository tests and older callers; the sync engine intentionally omits
  // it and uses the bounded SQLite iterator below.
  const stagedTelemetry: DocsSyncPromotionTelemetry = {
    source: options.staged ? "memory" : "staging",
    rowsRead: options.staged?.length ?? 0,
    batches: options.staged ? (options.staged.length ? 1 : 0) : 0,
    maxBatchSize: options.staged?.length ?? 0,
  };
  let membershipRows = schema.docsScopeMembership
    ? await db
        .select()
        .from(schema.docsScopeMembership)
        .where(
          and(
            eq(schema.docsScopeMembership.authScope, options.authScope),
            eq(schema.docsScopeMembership.scopeKey, scopeKey),
          ),
        )
    : [];
  // Include all account memberships to avoid deleting a shared UUID while a
  // different project/library scope still references it.
  let allMembershipRows = schema.docsScopeMembership
    ? await db
        .select()
        .from(schema.docsScopeMembership)
        .where(eq(schema.docsScopeMembership.authScope, options.authScope))
    : [];
  const newerReadonlyNodes = new Set<string>();
  const rememberNewerReadonly = (rows: typeof membershipRows) => {
    for (const row of rows) {
      if (row.tableName === "knowledge_nodes" && row.state !== "deleted"
        && (row.state !== "active" || row.readOnly || row.access === "read")) newerReadonlyNodes.add(row.entityKey);
    }
  };
  rememberNewerReadonly(membershipRows);
  const membershipByTable = new Map<string, Set<string>>();
  const membershipRefs = new Map<string, number>();
  for (const row of allMembershipRows) {
    if (row.state === "deleted") continue;
    const bucket = membershipByTable.get(row.tableName) ?? new Set<string>();
    bucket.add(row.entityKey);
    membershipByTable.set(row.tableName, bucket);
    const refKey = `${row.tableName}:${row.entityKey}`;
    membershipRefs.set(refKey, (membershipRefs.get(refKey) ?? 0) + 1);
  }
  const scopedMembership = new Map<string, Set<string>>();
  for (const row of membershipRows) {
    // Readonly/blocked rows still belong to this scope until an explicit
    // revoke/tombstone removes them.  Keeping them in the current-scope set
    // lets a later tombstone remove the row while preserving sibling refs.
    if (row.state === "deleted") continue;
    const bucket = scopedMembership.get(row.tableName) ?? new Set<string>();
    bucket.add(row.entityKey);
    scopedMembership.set(row.tableName, bucket);
  }
  const ensureMembership = (table: string, key: string): void => {
    const scopeBucket = scopedMembership.get(table) ?? new Set<string>();
    if (scopeBucket.has(key)) return;
    scopeBucket.add(key);
    scopedMembership.set(table, scopeBucket);
    const bucket = membershipByTable.get(table) ?? new Set<string>();
    bucket.add(key);
    membershipByTable.set(table, bucket);
    const refKey = `${table}:${key}`;
    membershipRefs.set(refKey, (membershipRefs.get(refKey) ?? 0) + 1);
  };
  const removeMembership = (table: string, key: string): void => {
    const scopeBucket = scopedMembership.get(table);
    if (!scopeBucket?.has(key)) return;
    scopeBucket.delete(key);
    const bucket = membershipByTable.get(table);
    if (!bucket?.has(key)) return;
    bucket.delete(key);
    const refKey = `${table}:${key}`;
    const count = (membershipRefs.get(refKey) ?? 1) - 1;
    if (count > 0) membershipRefs.set(refKey, count);
    else membershipRefs.delete(refKey);
  };
  const scopeAuthoritative = (table: string): Set<string> | null => {
    const ids = options.authoritative[table]?.ids;
    return ids == null ? null : new Set(ids);
  };
  const workspaceId = options.scopeId
    ?? options.authoritative.knowledge_nodes?.scopeId
    ?? options.authoritative.knowledge_supertags?.scopeId
    ?? options.authoritative.knowledge_fields?.scopeId;
  let legacyScopedNodeIds: string[] = [];
  let legacyScopedSupertagIds: string[] = [];
  let legacyScopedFieldIds: string[] = [];
  if (!schema.docsScopeMembership && workspaceId) {
    [legacyScopedNodeIds, legacyScopedSupertagIds, legacyScopedFieldIds] = await Promise.all([
      db
        .select({ id: schema.knowledgeNodes.id })
        .from(schema.knowledgeNodes)
        .where(eq(schema.knowledgeNodes.workspaceId, workspaceId))
        .then((rows) => rows.map((row) => row.id)),
      db
        .select({ id: schema.knowledgeSupertags.id })
        .from(schema.knowledgeSupertags)
        .where(eq(schema.knowledgeSupertags.workspaceId, workspaceId))
        .then((rows) => rows.map((row) => row.id)),
      db
        .select({ id: schema.knowledgeFields.id })
        .from(schema.knowledgeFields)
        .where(eq(schema.knowledgeFields.workspaceId, workspaceId))
        .then((rows) => rows.map((row) => row.id)),
    ]);
  }
  const scopedNodeIds = schema.docsScopeMembership
    ? [...(scopedMembership.get("knowledge_nodes") ?? new Set<string>())]
    : legacyScopedNodeIds;
  const scopedSupertagIds = schema.docsScopeMembership
    ? [...(scopedMembership.get("knowledge_supertags") ?? new Set<string>())]
    : legacyScopedSupertagIds;
  const scopedFieldIds = schema.docsScopeMembership
    ? [...(scopedMembership.get("knowledge_fields") ?? new Set<string>())]
    : legacyScopedFieldIds;
  // Membership-aware promotion reconciles relation keys from the scoped
  // projection below.  Scanning every relation table is both unnecessary and
  // expensive on a large library; retain the full-table fallback only for
  // pre-membership databases that have no scope discriminator at all.
  let localNodeSupertags: Array<{ nodeId: string; supertagId: string }> = [];
  let localFieldValues: Array<{ nodeId: string; fieldId: string }> = [];
  let localSupertagFields: Array<{ supertagId: string; fieldId: string }> = [];
  let localPlacements: Array<{ id: string; nodeId: string; parentNodeId: string }> = [];
  let localEdges: Array<{ id: string; sourceNodeId: string; targetNodeId: string }> = [];
  if (!schema.docsScopeMembership) {
    [localNodeSupertags, localFieldValues, localSupertagFields, localPlacements, localEdges] = await Promise.all([
      db.select({ nodeId: schema.knowledgeNodeSupertags.nodeId, supertagId: schema.knowledgeNodeSupertags.supertagId })
        .from(schema.knowledgeNodeSupertags),
      db.select({ nodeId: schema.knowledgeFieldValues.nodeId, fieldId: schema.knowledgeFieldValues.fieldId })
        .from(schema.knowledgeFieldValues),
      db.select({ supertagId: schema.knowledgeSupertagFields.supertagId, fieldId: schema.knowledgeSupertagFields.fieldId })
        .from(schema.knowledgeSupertagFields),
      db.select({ id: schema.knowledgeNodePlacements.id, nodeId: schema.knowledgeNodePlacements.nodeId, parentNodeId: schema.knowledgeNodePlacements.parentNodeId })
        .from(schema.knowledgeNodePlacements),
      db.select({ id: schema.knowledgeEdges.id, sourceNodeId: schema.knowledgeEdges.sourceNodeId, targetNodeId: schema.knowledgeEdges.targetNodeId })
        .from(schema.knowledgeEdges),
    ]);
  }
  const authoritativeIds = scopeAuthoritative;
  let staleNodes = authoritativeIds("knowledge_nodes") && scopedNodeIds.filter(
    (id) => !authoritativeIds("knowledge_nodes")!.has(id),
  );
  let staleSupertags = authoritativeIds("knowledge_supertags") && scopedSupertagIds.filter(
    (id) => !authoritativeIds("knowledge_supertags")!.has(id),
  );
  let staleFields = authoritativeIds("knowledge_fields") && scopedFieldIds.filter(
    (id) => !authoritativeIds("knowledge_fields")!.has(id),
  );
  // The terminal page is the authoritative membership set even when no row
  // changed in this run (digest-equal pages may have empty `changes`).
  if (schema.docsScopeMembership) {
    for (const table of tableNames) {
      for (const key of authoritativeIds(table) ?? []) {
        ensureMembership(table, key);
      }
    }
  }
  const txAny = (tx: any, table: any) => tx.insert(table);
  const setConflict = (tx: any, table: string, key: string, payload: unknown) => {
    const conflictPayload = payload as never;
    if (table === "knowledge_nodes") {
      tx.update(schema.knowledgeNodes)
        .set({ conflictPayload })
        .where(eq(schema.knowledgeNodes.id, key))
        .run();
    } else if (table === "knowledge_supertags") {
      tx.update(schema.knowledgeSupertags)
        .set({ conflictPayload })
        .where(eq(schema.knowledgeSupertags.id, key))
        .run();
    } else if (table === "knowledge_node_supertags") {
      const [nodeId, supertagId] = key.split(":", 2);
      tx.update(schema.knowledgeNodeSupertags)
        .set({ conflictPayload })
        .where(and(eq(schema.knowledgeNodeSupertags.nodeId, nodeId), eq(schema.knowledgeNodeSupertags.supertagId, supertagId)))
        .run();
    } else if (table === "knowledge_field_values") {
      const [nodeId, fieldId] = key.split(":", 2);
      tx.update(schema.knowledgeFieldValues)
        .set({ conflictPayload })
        .where(and(eq(schema.knowledgeFieldValues.nodeId, nodeId), eq(schema.knowledgeFieldValues.fieldId, fieldId)))
        .run();
    }
    tx.update(schema.outbox)
      .set({ conflictPayload: conflictPayload as never })
      .where(
        and(
          eq(schema.outbox.authScope, options.authScope),
          eq(schema.outbox.tableName, table),
          eq(schema.outbox.entityId, key),
          schema.outbox.docsScopeKey
            ? eq(schema.outbox.docsScopeKey, scopeKey)
            : undefined,
        ),
      )
      .run();
  };
  const upsertMembership = (tx: any, table: string, key: string, state = "active") => {
    if (table === "knowledge_nodes" && newerReadonlyNodes.has(key) && state === "active") state = "readonly";
    if (!schema.docsScopeMembership || !workspaceId) return;
    const scopeMeta = options.scopes?.find(
      (scope) => scope.workspace_id === workspaceId
        && (scope.project_id ?? null) === (options.projectId ?? null),
    );
    tx.insert(schema.docsScopeMembership)
      .values({
        authScope: options.authScope,
        scopeKey,
        scopeId: workspaceId,
        projectId: options.projectId ?? null,
        tableName: table,
        entityKey: key,
        state,
        access: state === "readonly" ? "read" : scopeMeta?.access ?? null,
        readOnly: state === "readonly" ? true : scopeMeta?.read_only ?? null,
        updatedAt: now,
      })
      .onConflictDoUpdate({
        target: [
          schema.docsScopeMembership.authScope,
          schema.docsScopeMembership.scopeKey,
          schema.docsScopeMembership.tableName,
          schema.docsScopeMembership.entityKey,
        ],
        set: {
          scopeId: workspaceId,
          projectId: options.projectId ?? null,
          state,
          access: state === "readonly" ? "read" : scopeMeta?.access ?? null,
          readOnly: state === "readonly" ? true : scopeMeta?.read_only ?? null,
          updatedAt: now,
        },
      })
      .run();
  };
  const removeMembershipTx = (tx: any, table: string, key: string): void => {
    if (!schema.docsScopeMembership) return;
    tx.delete(schema.docsScopeMembership)
      .where(
        and(
          eq(schema.docsScopeMembership.authScope, options.authScope),
          eq(schema.docsScopeMembership.scopeKey, scopeKey),
          eq(schema.docsScopeMembership.tableName, table),
          eq(schema.docsScopeMembership.entityKey, key),
        ),
      )
      .run();
  };
  const blockMembershipTx = (tx: any, table: string, key: string): void => {
    if (!schema.docsScopeMembership) return;
    tx.update(schema.docsScopeMembership)
      .set({ state: "blocked", updatedAt: now })
      .where(
        and(
          eq(schema.docsScopeMembership.authScope, options.authScope),
          eq(schema.docsScopeMembership.scopeKey, scopeKey),
          eq(schema.docsScopeMembership.tableName, table),
          eq(schema.docsScopeMembership.entityKey, key),
        ),
      )
      .run();
  };
  const applyOne = (tx: any, row: DocsSyncStagedRow): void => {
    const payload = row.tableName === "knowledge_nodes" && newerReadonlyNodes.has(row.entityKey)
      ? { ...row.payload, access: "read", read_only: true } : row.payload ?? {};
    const key = row.entityKey || docsCompositeKey(payload);
    if (!key) return;
    if (isProtected(row.tableName, key)) {
      const cached = row.tableName === "knowledge_nodes"
        ? tx.select().from(schema.knowledgeNodes).where(eq(schema.knowledgeNodes.id, key)).get?.()
        : null;
      // Content protection is independent from ACL. A verified owner/write
      // projection must not become a permission block merely because it is dirty.
      const state = !row.isTombstone && row.tableName === "knowledge_nodes"
        && preservedDocsNodeWritable(options, scopeKey, payload, cached) ? "active" : "blocked";
      upsertMembership(tx, row.tableName, key, state);
      setConflict(tx, row.tableName, key, payload);
      return;
    }
    if (row.isTombstone || payload.deleted === true) {
      removeMembershipTx(tx, row.tableName, key);
      removeMembership(row.tableName, key);
      if (schema.docsScopeMembership && membershipRefs.has(`${row.tableName}:${key}`)) {
        return;
      }
      if (row.tableName === "knowledge_nodes") tx.delete(schema.knowledgeNodes).where(eq(schema.knowledgeNodes.id, key)).run();
      else if (row.tableName === "knowledge_supertags") tx.delete(schema.knowledgeSupertags).where(eq(schema.knowledgeSupertags.id, key)).run();
      else if (row.tableName === "knowledge_node_supertags") {
        const [nodeId, supertagId] = key.split(":", 2);
        tx.delete(schema.knowledgeNodeSupertags).where(and(eq(schema.knowledgeNodeSupertags.nodeId, nodeId), eq(schema.knowledgeNodeSupertags.supertagId, supertagId))).run();
      } else if (row.tableName === "knowledge_field_values") {
        const [nodeId, fieldId] = key.split(":", 2);
        tx.delete(schema.knowledgeFieldValues).where(and(eq(schema.knowledgeFieldValues.nodeId, nodeId), eq(schema.knowledgeFieldValues.fieldId, fieldId))).run();
      } else if (row.tableName === "knowledge_fields") {
        tx.delete(schema.knowledgeFields).where(eq(schema.knowledgeFields.id, key)).run();
      } else if (row.tableName === "knowledge_supertag_fields") {
        const [supertagId, fieldId] = key.split(":", 2);
        tx.delete(schema.knowledgeSupertagFields).where(and(eq(schema.knowledgeSupertagFields.supertagId, supertagId), eq(schema.knowledgeSupertagFields.fieldId, fieldId))).run();
      } else if (row.tableName === "knowledge_node_placements") tx.delete(schema.knowledgeNodePlacements).where(eq(schema.knowledgeNodePlacements.id, key)).run();
      else if (row.tableName === "knowledge_edges") tx.delete(schema.knowledgeEdges).where(eq(schema.knowledgeEdges.id, key)).run();
      return;
    }
    upsertMembership(tx, row.tableName, key);
    if (row.tableName === "knowledge_nodes") {
      const values = remoteDocsNodeValues(payload as unknown as DocsNode, now);
      txAny(tx, schema.knowledgeNodes).values(values).onConflictDoUpdate({ target: schema.knowledgeNodes.id, set: remoteDocsNodeUpdateSet(values, payload.created_at as string | null) }).run();
    } else if (row.tableName === "knowledge_supertags") {
      txAny(tx, schema.knowledgeSupertags).values({
        id: payload.id,
        workspaceId: payload.workspace_id ?? null,
        parentSupertagId: payload.parent_supertag_id ?? null,
        systemKey: payload.system_key ?? null,
        definitionRole: payload.definition_role ?? "label",
        name: payload.name ?? "",
        baseType: payload.base_type ?? null,
        description: payload.description ?? null,
        icon: payload.icon ?? null,
        color: payload.color ?? null,
        templateJson: payload.template_json ?? null,
        pinnedFieldIds: payload.pinned_field_ids ?? [],
        configJson: payload.config_json ?? null,
        titleTemplate: payload.title_template ?? null,
        aiInstructions: payload.ai_instructions ?? null,
        createdAt: payload.created_at ?? now,
        updatedAt: payload.updated_at ?? now,
        serverUpdatedAt: payload.updated_at ?? now,
        dirty: false,
        conflictPayload: null,
      }).onConflictDoUpdate({ target: schema.knowledgeSupertags.id, set: {
        workspaceId: payload.workspace_id ?? null,
        parentSupertagId: payload.parent_supertag_id ?? null,
        systemKey: payload.system_key ?? null,
        definitionRole: payload.definition_role ?? "label",
        name: payload.name ?? "",
        baseType: payload.base_type ?? null,
        description: payload.description ?? null,
        icon: payload.icon ?? null,
        color: payload.color ?? null,
        templateJson: payload.template_json ?? null,
        pinnedFieldIds: payload.pinned_field_ids ?? [],
        configJson: payload.config_json ?? null,
        titleTemplate: payload.title_template ?? null,
        aiInstructions: payload.ai_instructions ?? null,
        updatedAt: payload.updated_at ?? now,
        serverUpdatedAt: payload.updated_at ?? now,
        dirty: false,
        conflictPayload: null,
      } }).run();
    } else if (row.tableName === "knowledge_fields") {
      const values = {
        id: payload.id,
        workspaceId: payload.workspace_id ?? null,
        supertagId: payload.supertag_id ?? null,
        systemKey: payload.system_key ?? null,
        name: payload.name ?? "",
        fieldType: payload.field_type ?? "text",
        required: Boolean(payload.required),
        optionsJson: payload.options_json ?? null,
        defaultValueJson: payload.default_value_json ?? null,
        sortOrder: payload.sort_order ?? null,
        createdAt: payload.created_at ?? now,
        updatedAt: payload.updated_at ?? now,
      };
      txAny(tx, schema.knowledgeFields).values(values).onConflictDoUpdate({ target: schema.knowledgeFields.id, set: values }).run();
    } else if (row.tableName === "knowledge_supertag_fields") {
      txAny(tx, schema.knowledgeSupertagFields).values({
        supertagId: payload.supertag_id,
        fieldId: payload.field_id,
        sortOrder: payload.sort_order ?? null,
        required: Boolean(payload.required),
        showInTemplate: Boolean(payload.show_in_template),
        optional: Boolean(payload.optional),
        createdAt: payload.created_at ?? null,
      }).onConflictDoUpdate({ target: [schema.knowledgeSupertagFields.supertagId, schema.knowledgeSupertagFields.fieldId], set: {
        sortOrder: payload.sort_order ?? null,
        required: Boolean(payload.required),
        showInTemplate: Boolean(payload.show_in_template),
        optional: Boolean(payload.optional),
        createdAt: payload.created_at ?? null,
      } }).run();
    } else if (row.tableName === "knowledge_node_supertags") {
      txAny(tx, schema.knowledgeNodeSupertags).values({
        nodeId: payload.node_id,
        supertagId: payload.supertag_id,
        createdAt: payload.created_at ?? null,
        updatedAt: payload.updated_at ?? payload.created_at ?? null,
        serverUpdatedAt: payload.updated_at ?? payload.created_at ?? null,
        dirty: false,
        conflictPayload: null,
        createdBy: payload.created_by ?? null,
      }).onConflictDoUpdate({ target: [schema.knowledgeNodeSupertags.nodeId, schema.knowledgeNodeSupertags.supertagId], set: {
        createdAt: payload.created_at ?? null,
        updatedAt: payload.updated_at ?? payload.created_at ?? null,
        serverUpdatedAt: payload.updated_at ?? payload.created_at ?? null,
        dirty: false,
        conflictPayload: null,
        createdBy: payload.created_by ?? null,
      } }).run();
    } else if (row.tableName === "knowledge_field_values") {
      txAny(tx, schema.knowledgeFieldValues).values({
        nodeId: payload.node_id,
        fieldId: payload.field_id,
        valueJson: payload.value_json ?? null,
        valueText: payload.value_text ?? null,
        valueNumber: payload.value_number ?? null,
        valueDatetime: payload.value_datetime ?? null,
        targetNodeId: payload.target_node_id ?? null,
        updatedAt: payload.updated_at ?? now,
        serverUpdatedAt: payload.updated_at ?? now,
        dirty: false,
        conflictPayload: null,
        updatedBy: payload.updated_by ?? null,
      }).onConflictDoUpdate({ target: [schema.knowledgeFieldValues.nodeId, schema.knowledgeFieldValues.fieldId], set: {
        valueJson: payload.value_json ?? null,
        valueText: payload.value_text ?? null,
        valueNumber: payload.value_number ?? null,
        valueDatetime: payload.value_datetime ?? null,
        targetNodeId: payload.target_node_id ?? null,
        updatedAt: payload.updated_at ?? now,
        serverUpdatedAt: payload.updated_at ?? now,
        dirty: false,
        conflictPayload: null,
        updatedBy: payload.updated_by ?? null,
      } }).run();
    } else if (row.tableName === "knowledge_node_placements") {
      txAny(tx, schema.knowledgeNodePlacements).values({
        id: payload.id,
        nodeId: payload.node_id,
        parentNodeId: payload.parent_node_id,
        sortOrder: payload.sort_order ?? null,
        collapsed: Boolean(payload.collapsed),
        createdBy: payload.created_by ?? null,
        createdAt: payload.created_at ?? null,
      }).onConflictDoUpdate({ target: schema.knowledgeNodePlacements.id, set: {
        nodeId: payload.node_id,
        parentNodeId: payload.parent_node_id,
        sortOrder: payload.sort_order ?? null,
        collapsed: Boolean(payload.collapsed),
        createdBy: payload.created_by ?? null,
        createdAt: payload.created_at ?? null,
      } }).run();
    } else if (row.tableName === "knowledge_edges") {
      txAny(tx, schema.knowledgeEdges).values({
        id: payload.id,
        sourceNodeId: payload.source_node_id,
        targetNodeId: payload.target_node_id,
        relationType: payload.relation_type ?? null,
        confidence: payload.confidence ?? null,
        createdBy: payload.created_by ?? null,
        createdAt: payload.created_at ?? null,
      }).onConflictDoUpdate({ target: schema.knowledgeEdges.id, set: {
        sourceNodeId: payload.source_node_id,
        targetNodeId: payload.target_node_id,
        relationType: payload.relation_type ?? null,
        confidence: payload.confidence ?? null,
        createdBy: payload.created_by ?? null,
        createdAt: payload.created_at ?? null,
      } }).run();
    }
  };
  const applyStagedRows = (tx: any): void => {
    if (options.staged) {
      // Keep the old table ordering for compatibility callers.  This path is
      // intentionally only used when a caller explicitly supplies an array.
      const grouped = new Map<string, DocsSyncStagedRow[]>();
      for (const row of options.staged) {
        const bucket = grouped.get(row.tableName) ?? [];
        bucket.push(row);
        grouped.set(row.tableName, bucket);
      }
      for (const table of tableNames) {
        for (const row of grouped.get(table) ?? []) applyOne(tx, row);
      }
      return;
    }

    // Expo SQLite exposes synchronous `.all()` reads inside a transaction.
    // Read each table with a keyset cursor so only one bounded batch of JSON
    // payloads is retained at any point.  The staging rows are not deleted
    // until the transaction reaches its finalization block, so this cursor is
    // stable for the whole atomic promotion.
    if (typeof tx.select !== "function") {
      throw new Error("Docs staging promotion requires transactional SQLite reads");
    }
    for (const table of tableNames) {
      let lastEntityKey: string | null = null;
      while (true) {
        const predicates: any[] = [
          eq(schema.docsSyncStaging.runId, options.runId),
          eq(schema.docsSyncStaging.authScope, options.authScope),
          eq(schema.docsSyncStaging.tableName, table),
          ...(lastEntityKey == null
            ? []
            : [gt(schema.docsSyncStaging.entityKey, lastEntityKey)]),
        ];
        const query: any = tx
          .select()
          .from(schema.docsSyncStaging)
          .where(and(...predicates))
          .orderBy(asc(schema.docsSyncStaging.entityKey))
          .limit(DOCS_STAGED_PROMOTION_BATCH_SIZE);
        const rows = docsTxRows(query);
        if (rows == null) {
          throw new Error("Docs staging promotion query does not support bounded reads");
        }
        if (!rows.length) break;
        stagedTelemetry.batches += 1;
        stagedTelemetry.rowsRead += rows.length;
        stagedTelemetry.maxBatchSize = Math.max(
          stagedTelemetry.maxBatchSize,
          rows.length,
        );
        for (const row of rows) {
          let payload: Record<string, unknown> | null = null;
          if (row.payloadJson && typeof row.payloadJson === "object") {
            payload = row.payloadJson as Record<string, unknown>;
          } else if (typeof row.payloadJson === "string") {
            try {
              const parsed = JSON.parse(row.payloadJson) as unknown;
              payload = parsed && typeof parsed === "object"
                ? parsed as Record<string, unknown>
                : null;
            } catch {
              payload = null;
            }
          }
          applyOne(tx, {
            tableName: String(row.tableName ?? table),
            entityKey: String(row.entityKey ?? ""),
            payload,
            isTombstone: Boolean(row.isTombstone),
          });
        }
        const nextEntityKey: unknown = rows[rows.length - 1]?.entityKey;
        if (typeof nextEntityKey !== "string" || !nextEntityKey.length) break;
        if (nextEntityKey === lastEntityKey) break;
        lastEntityKey = nextEntityKey;
        if (rows.length < DOCS_STAGED_PROMOTION_BATCH_SIZE) break;
      }
    }
  };
  db.transaction((tx) => {
    // Expo SQLite transactions expose synchronous `.all()` reads.  Refresh
    advanceDocsPermissionReadEpoch();
    // protection state at the transaction boundary so an outbox/dirty edit
    // created after the preflight snapshot cannot be overwritten by this
    // promotion.  Legacy test doubles may not expose `.all()`; their preflight
    // sets remain the compatibility fallback.
    if (typeof tx.select === "function") {
      const txSelectAll = (query: any): any[] => {
        try {
          return typeof query?.all === "function" ? query.all() : [];
        } catch {
          return [];
        }
      };
      for (const table of tableNames) {
        const rows = txSelectAll(
          tx
            .select({
              entityId: schema.outbox.entityId,
              docsScopeKey: schema.outbox.docsScopeKey,
            })
            .from(schema.outbox)
            .where(
              and(
                eq(schema.outbox.authScope, options.authScope),
                eq(schema.outbox.tableName, table),
              ),
            ),
        );
        const current = preservation.get(table) ?? {
          outbox: new Set<string>(),
          dirty: new Set<string>(),
        };
        for (const row of rows) {
          if (
            row.entityId != null
            && row.docsScopeKey === scopeKey
          ) current.outbox.add(String(row.entityId));
        }
        preservation.set(table, current);
      }
      const dirtyNodeRows = txSelectAll(
        tx.select({ id: schema.knowledgeNodes.id })
          .from(schema.knowledgeNodes)
          .where(eq(schema.knowledgeNodes.dirty, true)),
      );
      const dirtySupertagRows = txSelectAll(
        tx.select({ id: schema.knowledgeSupertags.id })
          .from(schema.knowledgeSupertags)
          .where(eq(schema.knowledgeSupertags.dirty, true)),
      );
      const dirtyNodeSupertagRows = txSelectAll(
        tx.select({
          nodeId: schema.knowledgeNodeSupertags.nodeId,
          supertagId: schema.knowledgeNodeSupertags.supertagId,
        })
          .from(schema.knowledgeNodeSupertags)
          .where(eq(schema.knowledgeNodeSupertags.dirty, true)),
      );
      const dirtyFieldValueRows = txSelectAll(
        tx.select({
          nodeId: schema.knowledgeFieldValues.nodeId,
          fieldId: schema.knowledgeFieldValues.fieldId,
        })
          .from(schema.knowledgeFieldValues)
          .where(eq(schema.knowledgeFieldValues.dirty, true)),
      );
      for (const row of dirtyNodeRows) dirtyNodes.add(row.id);
      for (const row of dirtySupertagRows) dirtySupertags.add(row.id);
      for (const row of dirtyNodeSupertagRows) {
        dirtyNodeSupertags.add(`${row.nodeId}:${row.supertagId}`);
      }
      for (const row of dirtyFieldValueRows) {
        dirtyFieldValues.add(`${row.nodeId}:${row.fieldId}`);
      }
      if (schema.docsScopeMembership) {
        // Membership can change while preflight queries are awaiting.  Rebuild
        // the scope/ref maps from the transaction snapshot before deriving
        // stale IDs so a concurrent sibling project keeps a shared UUID alive.
        const currentRows = txSelectAll(
          tx
            .select()
            .from(schema.docsScopeMembership)
            .where(
              and(
                eq(schema.docsScopeMembership.authScope, options.authScope),
                eq(schema.docsScopeMembership.scopeKey, scopeKey),
              ),
            ),
        );
        rememberNewerReadonly(currentRows);
        const currentAllRows = txSelectAll(
          tx
            .select()
            .from(schema.docsScopeMembership)
            .where(eq(schema.docsScopeMembership.authScope, options.authScope)),
        );
        membershipByTable.clear();
        membershipRefs.clear();
        scopedMembership.clear();
        for (const row of currentAllRows) {
          if (row.state === "deleted") continue;
          const bucket = membershipByTable.get(row.tableName) ?? new Set<string>();
          bucket.add(row.entityKey);
          membershipByTable.set(row.tableName, bucket);
          const refKey = `${row.tableName}:${row.entityKey}`;
          membershipRefs.set(refKey, (membershipRefs.get(refKey) ?? 0) + 1);
        }
        for (const row of currentRows) {
          if (row.state === "deleted") continue;
          const bucket = scopedMembership.get(row.tableName) ?? new Set<string>();
          bucket.add(row.entityKey);
          scopedMembership.set(row.tableName, bucket);
        }
        const currentNodeIds = [...(scopedMembership.get("knowledge_nodes") ?? new Set<string>())];
        const currentSupertagIds = [...(scopedMembership.get("knowledge_supertags") ?? new Set<string>())];
        const currentFieldIds = [...(scopedMembership.get("knowledge_fields") ?? new Set<string>())];
        staleNodes = authoritativeIds("knowledge_nodes")
          && currentNodeIds.filter((id) => !authoritativeIds("knowledge_nodes")!.has(id));
        staleSupertags = authoritativeIds("knowledge_supertags")
          && currentSupertagIds.filter((id) => !authoritativeIds("knowledge_supertags")!.has(id));
        staleFields = authoritativeIds("knowledge_fields")
          && currentFieldIds.filter((id) => !authoritativeIds("knowledge_fields")!.has(id));
      }
    }
    // Persist the complete authoritative membership set in the same
    // transaction as live rows.  This is what makes same-UUID entities from
    // two project scopes safe across a restart or partial page failure.
    if (schema.docsScopeMembership) {
      for (const table of tableNames) {
        for (const key of authoritativeIds(table) ?? []) {
          upsertMembership(tx, table, key);
        }
      }
    }
    applyStagedRows(tx);
    const pendingCreates = new Set<string>();
    const writableScope = writableDocsPromotionScope(options, scopeKey);
    if (writableScope && schema.docsScopeMembership) {
      const query = tx.select({ entityId: schema.outbox.entityId }).from(schema.outbox).where(and(
        eq(schema.outbox.authScope, options.authScope), eq(schema.outbox.docsScopeKey, scopeKey),
        eq(schema.outbox.tableName, "knowledge_nodes"), eq(schema.outbox.action, "create"),
      ));
      for (const op of typeof query.all === "function" ? query.all() : []) {
        const node = tx.select().from(schema.knowledgeNodes).where(eq(schema.knowledgeNodes.id, op.entityId)).get?.();
        const membership = tx.select().from(schema.docsScopeMembership).where(and(
          eq(schema.docsScopeMembership.authScope, options.authScope), eq(schema.docsScopeMembership.scopeKey, scopeKey),
          eq(schema.docsScopeMembership.tableName, "knowledge_nodes"), eq(schema.docsScopeMembership.entityKey, op.entityId),
        )).get?.();
        if (node?.workspaceId === writableScope.workspace_id
          && (node.projectId ?? null) === (writableScope.project_id ?? null)
          && node.readOnly === false && ["owner", "write"].includes(node.access ?? "")
          && membership?.state === "active" && membership.readOnly === false
          && ["owner", "write"].includes(membership.access ?? "")) pendingCreates.add(op.entityId);
      }
      const boundary = Date.parse(options.snapshotServerTime ?? "");
      if (Number.isFinite(boundary)) {
        for (const id of staleNodes || []) {
          const node = tx.select().from(schema.knowledgeNodes).where(eq(schema.knowledgeNodes.id, id)).get?.();
          const membership = tx.select().from(schema.docsScopeMembership).where(and(
            eq(schema.docsScopeMembership.authScope, options.authScope), eq(schema.docsScopeMembership.scopeKey, scopeKey),
            eq(schema.docsScopeMembership.tableName, "knowledge_nodes"), eq(schema.docsScopeMembership.entityKey, id),
          )).get?.();
          if (node?.workspaceId === writableScope.workspace_id
            && (node.projectId ?? null) === (writableScope.project_id ?? null)
            && node.createdBy === options.authScope.slice("auth:".length)
            && node.serverUpdatedAt && typeof node.createdAt === "string"
            && compareDocsVersions(node.createdAt, options.snapshotServerTime!) === 1
            && node.readOnly === false && ["owner", "write"].includes(node.access ?? "")
            && membership?.state === "active" && membership.readOnly === false
            && ["owner", "write"].includes(membership.access ?? "")) pendingCreates.add(id);
        }
      }
    }
    // Backend sends tombstones as an empty list and authoritative_ids on the
    // terminal page.  Reconcile only the requested workspace; never delete a
    // row belonging to another account/scope that happens to share SQLite.
    for (const id of staleNodes || []) {
      if (pendingCreates.has(id)) continue;
      if (isProtected("knowledge_nodes", id)) {
        blockMembershipTx(tx, "knowledge_nodes", id);
        setConflict(tx, "knowledge_nodes", id, {
          id,
          deleted: true,
          authoritative_scope_id: workspaceId,
        });
        tx.update(schema.knowledgeNodes)
          .set({ access: "read", readOnly: true })
          .where(eq(schema.knowledgeNodes.id, id))
          .run();
        continue;
      }
      removeMembershipTx(tx, "knowledge_nodes", id);
      removeMembership("knowledge_nodes", id);
      if (schema.docsScopeMembership && membershipRefs.has(`knowledge_nodes:${id}`)) {
        continue;
      }
      if (!schema.docsScopeMembership) {
        tx.delete(schema.knowledgeNodeSupertags)
          .where(inArray(schema.knowledgeNodeSupertags.nodeId, [id]))
          .run();
        tx.delete(schema.knowledgeFieldValues)
          .where(inArray(schema.knowledgeFieldValues.nodeId, [id]))
          .run();
        tx.delete(schema.knowledgeNodePlacements)
          .where(
            drizzleOrm.or(
              eq(schema.knowledgeNodePlacements.nodeId, id),
              eq(schema.knowledgeNodePlacements.parentNodeId, id),
            ),
          )
          .run();
        tx.delete(schema.knowledgeEdges)
          .where(
            drizzleOrm.or(
              eq(schema.knowledgeEdges.sourceNodeId, id),
              eq(schema.knowledgeEdges.targetNodeId, id),
            ),
          )
          .run();
      }
      tx.delete(schema.knowledgeNodes).where(eq(schema.knowledgeNodes.id, id)).run();
    }
    for (const id of staleSupertags || []) {
      if (isProtected("knowledge_supertags", id)) {
        blockMembershipTx(tx, "knowledge_supertags", id);
        setConflict(tx, "knowledge_supertags", id, {
          id,
          deleted: true,
          authoritative_scope_id: workspaceId,
        });
        continue;
      }
      removeMembershipTx(tx, "knowledge_supertags", id);
      removeMembership("knowledge_supertags", id);
      if (schema.docsScopeMembership && membershipRefs.has(`knowledge_supertags:${id}`)) {
        continue;
      }
      if (!schema.docsScopeMembership) {
        tx.delete(schema.knowledgeNodeSupertags)
          .where(eq(schema.knowledgeNodeSupertags.supertagId, id))
          .run();
        tx.delete(schema.knowledgeSupertagFields)
          .where(eq(schema.knowledgeSupertagFields.supertagId, id))
          .run();
      }
      tx.delete(schema.knowledgeSupertags)
        .where(eq(schema.knowledgeSupertags.id, id))
        .run();
    }
    for (const id of staleFields || []) {
      if (isProtected("knowledge_fields", id)) {
        blockMembershipTx(tx, "knowledge_fields", id);
        setConflict(tx, "knowledge_fields", id, {
          id,
          deleted: true,
          authoritative_scope_id: workspaceId,
        });
        continue;
      }
      removeMembershipTx(tx, "knowledge_fields", id);
      removeMembership("knowledge_fields", id);
      if (schema.docsScopeMembership && membershipRefs.has(`knowledge_fields:${id}`)) {
        continue;
      }
      if (!schema.docsScopeMembership) {
        tx.delete(schema.knowledgeFieldValues)
          .where(eq(schema.knowledgeFieldValues.fieldId, id))
          .run();
        tx.delete(schema.knowledgeSupertagFields)
          .where(eq(schema.knowledgeSupertagFields.fieldId, id))
          .run();
      }
      tx.delete(schema.knowledgeFields).where(eq(schema.knowledgeFields.id, id)).run();
    }
    const nodeScope = new Set(
      schema.docsScopeMembership
        ? [...(scopedMembership.get("knowledge_nodes") ?? new Set<string>())]
        : scopedNodeIds,
    );
    const supertagScope = new Set(
      schema.docsScopeMembership
        ? [...(scopedMembership.get("knowledge_supertags") ?? new Set<string>())]
        : scopedSupertagIds,
    );
    const fieldScope = new Set(
      schema.docsScopeMembership
        ? [...(scopedMembership.get("knowledge_fields") ?? new Set<string>())]
        : scopedFieldIds,
    );
    const reconcileRelation = (
      table: string,
      key: string,
      inScope: boolean,
      authoritative: Set<string> | null,
      remove: () => void,
    ) => {
      if (!inScope || !authoritative || authoritative.has(key)) return;
      if (isProtected(table, key)) {
        blockMembershipTx(tx, table, key);
        const [first, second] = key.split(":", 2);
        setConflict(tx, table, key, {
          ...(table === "knowledge_node_supertags"
            ? { node_id: first, supertag_id: second }
            : table === "knowledge_field_values"
              ? { node_id: first, field_id: second }
              : { supertag_id: first, field_id: second }),
          deleted: true,
        });
      } else {
        removeMembershipTx(tx, table, key);
        removeMembership(table, key);
        if (!schema.docsScopeMembership || !membershipRefs.has(`${table}:${key}`)) {
          remove();
        }
      }
    };
    const nodeSupertagAuth = authoritativeIds("knowledge_node_supertags");
    for (const row of localNodeSupertags) {
      const key = `${row.nodeId}:${row.supertagId}`;
      reconcileRelation(
        "knowledge_node_supertags",
        key,
        nodeScope.has(row.nodeId) || supertagScope.has(row.supertagId),
        nodeSupertagAuth,
        () => tx.delete(schema.knowledgeNodeSupertags).where(and(eq(schema.knowledgeNodeSupertags.nodeId, row.nodeId), eq(schema.knowledgeNodeSupertags.supertagId, row.supertagId))).run(),
      );
    }
    const fieldValueAuth = authoritativeIds("knowledge_field_values");
    for (const row of localFieldValues) {
      const key = `${row.nodeId}:${row.fieldId}`;
      reconcileRelation(
        "knowledge_field_values",
        key,
        nodeScope.has(row.nodeId) || fieldScope.has(row.fieldId),
        fieldValueAuth,
        () => tx.delete(schema.knowledgeFieldValues).where(and(eq(schema.knowledgeFieldValues.nodeId, row.nodeId), eq(schema.knowledgeFieldValues.fieldId, row.fieldId))).run(),
      );
    }
    const supertagFieldAuth = authoritativeIds("knowledge_supertag_fields");
    for (const row of localSupertagFields) {
      const key = `${row.supertagId}:${row.fieldId}`;
      reconcileRelation(
        "knowledge_supertag_fields",
        key,
        supertagScope.has(row.supertagId) || fieldScope.has(row.fieldId),
        supertagFieldAuth,
        () => tx.delete(schema.knowledgeSupertagFields).where(and(eq(schema.knowledgeSupertagFields.supertagId, row.supertagId), eq(schema.knowledgeSupertagFields.fieldId, row.fieldId))).run(),
      );
    }
    const placementAuth = authoritativeIds("knowledge_node_placements");
    for (const row of localPlacements) {
      if (!placementAuth || placementAuth.has(row.id)) continue;
      if (nodeScope.has(row.nodeId) || nodeScope.has(row.parentNodeId)) {
        if (isProtected("knowledge_node_placements", row.id)) {
          blockMembershipTx(tx, "knowledge_node_placements", row.id);
          setConflict(tx, "knowledge_node_placements", row.id, {
            id: row.id,
            deleted: true,
          });
          continue;
        }
        removeMembershipTx(tx, "knowledge_node_placements", row.id);
        removeMembership("knowledge_node_placements", row.id);
        if (!schema.docsScopeMembership || !membershipRefs.has(`knowledge_node_placements:${row.id}`)) {
          tx.delete(schema.knowledgeNodePlacements).where(eq(schema.knowledgeNodePlacements.id, row.id)).run();
        }
      }
    }
    const edgeAuth = authoritativeIds("knowledge_edges");
    for (const row of localEdges) {
      if (!edgeAuth || edgeAuth.has(row.id)) continue;
      if (nodeScope.has(row.sourceNodeId) || nodeScope.has(row.targetNodeId)) {
        if (isProtected("knowledge_edges", row.id)) {
          blockMembershipTx(tx, "knowledge_edges", row.id);
          setConflict(tx, "knowledge_edges", row.id, {
            id: row.id,
            deleted: true,
          });
          continue;
        }
        removeMembershipTx(tx, "knowledge_edges", row.id);
        removeMembership("knowledge_edges", row.id);
        if (!schema.docsScopeMembership || !membershipRefs.has(`knowledge_edges:${row.id}`)) {
          tx.delete(schema.knowledgeEdges).where(eq(schema.knowledgeEdges.id, row.id)).run();
        }
      }
    }
    if (schema.docsScopeMembership) {
      // With membership available, stale relations are reconciled directly
      // from the current scope's entity keys.  This preserves hard deletes
      // even when the server sends an empty changes/tombstones page, without
      // scanning every relation row in the local library.
      for (const key of scopedMembership.get("knowledge_node_supertags") ?? []) {
        reconcileRelation(
          "knowledge_node_supertags",
          key,
          true,
          nodeSupertagAuth,
          () => {
            const [nodeId, supertagId] = key.split(":", 2);
            tx.delete(schema.knowledgeNodeSupertags)
              .where(and(eq(schema.knowledgeNodeSupertags.nodeId, nodeId), eq(schema.knowledgeNodeSupertags.supertagId, supertagId)))
              .run();
          },
        );
      }
      for (const key of scopedMembership.get("knowledge_field_values") ?? []) {
        reconcileRelation(
          "knowledge_field_values",
          key,
          true,
          fieldValueAuth,
          () => {
            const [nodeId, fieldId] = key.split(":", 2);
            tx.delete(schema.knowledgeFieldValues)
              .where(and(eq(schema.knowledgeFieldValues.nodeId, nodeId), eq(schema.knowledgeFieldValues.fieldId, fieldId)))
              .run();
          },
        );
      }
      for (const key of scopedMembership.get("knowledge_supertag_fields") ?? []) {
        reconcileRelation(
          "knowledge_supertag_fields",
          key,
          true,
          supertagFieldAuth,
          () => {
            const [supertagId, fieldId] = key.split(":", 2);
            tx.delete(schema.knowledgeSupertagFields)
              .where(and(eq(schema.knowledgeSupertagFields.supertagId, supertagId), eq(schema.knowledgeSupertagFields.fieldId, fieldId)))
              .run();
          },
        );
      }
      for (const key of scopedMembership.get("knowledge_node_placements") ?? []) {
        if (!placementAuth || placementAuth.has(key)) continue;
        if (isProtected("knowledge_node_placements", key)) {
          blockMembershipTx(tx, "knowledge_node_placements", key);
          setConflict(tx, "knowledge_node_placements", key, { id: key, deleted: true });
          continue;
        }
        removeMembershipTx(tx, "knowledge_node_placements", key);
        removeMembership("knowledge_node_placements", key);
        if (!membershipRefs.has(`knowledge_node_placements:${key}`)) {
          tx.delete(schema.knowledgeNodePlacements)
            .where(eq(schema.knowledgeNodePlacements.id, key))
            .run();
        }
      }
      for (const key of scopedMembership.get("knowledge_edges") ?? []) {
        if (!edgeAuth || edgeAuth.has(key)) continue;
        if (isProtected("knowledge_edges", key)) {
          blockMembershipTx(tx, "knowledge_edges", key);
          setConflict(tx, "knowledge_edges", key, { id: key, deleted: true });
          continue;
        }
        removeMembershipTx(tx, "knowledge_edges", key);
        removeMembership("knowledge_edges", key);
        if (!membershipRefs.has(`knowledge_edges:${key}`)) {
          tx.delete(schema.knowledgeEdges)
            .where(eq(schema.knowledgeEdges.id, key))
            .run();
        }
      }
    }
    if (options.scopeSet) {
      reconcileDocsScopeSetTx(
        tx,
        options.authScope,
        options.scopeSet.previousScopes,
        options.scopeSet.newScopes,
        options.finalize?.serverTime ?? now,
      );
    }
    if (options.finalize) {
      const finalize = options.finalize;
      const saveSyncState = (
        tableName: string,
        values: { lastPulledAt?: string | null; cursor?: string | null },
      ) => {
        tx.insert(schema.syncState)
          .values({
            tableName,
            lastPulledAt: values.lastPulledAt ?? null,
            lastPushedAt: null,
            cursor: values.cursor ?? null,
          })
          .onConflictDoUpdate({
            target: schema.syncState.tableName,
            set: values,
          })
          .run();
      };
      for (const [table, digest] of Object.entries(finalize.digestByTable)) {
        const key = finalize.digestKeys[table];
        if (key && digest) saveSyncState(key, { cursor: digest });
      }
      saveSyncState(finalize.scopeDigestKey, { cursor: finalize.scopeDigest });
      if (finalize.scopeRevisionKey && finalize.scopeRevision) {
        saveSyncState(finalize.scopeRevisionKey, {
          cursor: finalize.scopeRevision,
        });
      }
      saveSyncState(finalize.lastPulledKey, { lastPulledAt: finalize.serverTime });
      if (finalize.scopesKey && options.scopes) {
        saveSyncState(finalize.scopesKey, {
          cursor: JSON.stringify(options.scopes),
        });
      }
      if (finalize.workspaceKey && finalize.workspaceId) {
        saveSyncState(finalize.workspaceKey, {
          cursor: finalize.workspaceId,
        });
      }
      tx.update(schema.docsSyncRuns)
        .set({ state: "completed", updatedAt: finalize.serverTime })
        .where(
          and(
            eq(schema.docsSyncRuns.runId, options.runId),
            eq(schema.docsSyncRuns.authScope, options.authScope),
          ),
        )
        .run();
      tx.delete(schema.docsSyncStaging)
        .where(
          and(
            eq(schema.docsSyncStaging.runId, options.runId),
            eq(schema.docsSyncStaging.authScope, options.authScope),
          ),
        )
        .run();
    }
  });
  return stagedTelemetry;
}

/* ------------------------------------------------------------------------- *
 * Native async promotion
 * ------------------------------------------------------------------------- *
 * The compatibility implementation above is intentionally retained for
 * callers that explicitly pass `options.staged`.  The sync engine never does
 * that: production snapshots use the native async implementation below so
 * every read and write participates in one SQLite exclusive transaction.
 */

type RawDocsStaging = {
  table_name: string;
  entity_key: string;
  payload_json: unknown;
  is_tombstone: unknown;
};

function sqliteBoolean(value: unknown): boolean {
  return value === true || value === 1 || value === "1";
}

function decodeDocsSqlJson<T>(value: unknown, fallback: T): T {
  if (typeof value !== "string") return (value as T) ?? fallback;
  try {
    return (JSON.parse(value) as T) ?? fallback;
  } catch {
    return fallback;
  }
}

function sqlJson(value: unknown): string | null {
  return encodeDocsJson(value);
}

function sqlBoolean(value: unknown): number | null {
  return encodeDocsBoolean(value);
}

async function docsTxAll<T>(
  tx: DocsSqliteAsyncTransaction,
  source: string,
  ...params: unknown[]
): Promise<T[]> {
  return tx.getAllAsync<T>(source, ...params);
}

async function deleteDocsLiveRowAsync(
  tx: DocsSqliteAsyncTransaction,
  table: string,
  key: string,
): Promise<void> {
  if (table === "knowledge_nodes") {
    await tx.runAsync("DELETE FROM knowledge_nodes WHERE id = ?", key);
  } else if (table === "knowledge_supertags") {
    await tx.runAsync("DELETE FROM knowledge_supertags WHERE id = ?", key);
  } else if (table === "knowledge_fields") {
    await tx.runAsync("DELETE FROM knowledge_fields WHERE id = ?", key);
  } else if (table === "knowledge_node_supertags") {
    const [nodeId, supertagId] = key.split(":", 2);
    await tx.runAsync(
      "DELETE FROM knowledge_node_supertags WHERE node_id = ? AND supertag_id = ?",
      nodeId,
      supertagId,
    );
  } else if (table === "knowledge_supertag_fields") {
    const [supertagId, fieldId] = key.split(":", 2);
    await tx.runAsync(
      "DELETE FROM knowledge_supertag_fields WHERE supertag_id = ? AND field_id = ?",
      supertagId,
      fieldId,
    );
  } else if (table === "knowledge_field_values") {
    const [nodeId, fieldId] = key.split(":", 2);
    await tx.runAsync(
      "DELETE FROM knowledge_field_values WHERE node_id = ? AND field_id = ?",
      nodeId,
      fieldId,
    );
  } else if (table === "knowledge_node_placements") {
    await tx.runAsync("DELETE FROM knowledge_node_placements WHERE id = ?", key);
  } else if (table === "knowledge_edges") {
    await tx.runAsync("DELETE FROM knowledge_edges WHERE id = ?", key);
  }
}

async function setDocsConflictAsync(
  tx: DocsSqliteAsyncTransaction,
  options: DocsSyncPromotionOptions,
  scopeKey: string,
  table: string,
  key: string,
  payload: unknown,
): Promise<void> {
  const conflictPayload = sqlJson(payload);
  if (table === "knowledge_nodes") {
    await tx.runAsync(
      "UPDATE knowledge_nodes SET conflict_payload = ? WHERE id = ?",
      conflictPayload,
      key,
    );
  } else if (table === "knowledge_supertags") {
    await tx.runAsync(
      "UPDATE knowledge_supertags SET conflict_payload = ? WHERE id = ?",
      conflictPayload,
      key,
    );
  } else if (table === "knowledge_node_supertags") {
    const [nodeId, supertagId] = key.split(":", 2);
    await tx.runAsync(
      "UPDATE knowledge_node_supertags SET conflict_payload = ? WHERE node_id = ? AND supertag_id = ?",
      conflictPayload,
      nodeId,
      supertagId,
    );
  } else if (table === "knowledge_field_values") {
    const [nodeId, fieldId] = key.split(":", 2);
    await tx.runAsync(
      "UPDATE knowledge_field_values SET conflict_payload = ? WHERE node_id = ? AND field_id = ?",
      conflictPayload,
      nodeId,
      fieldId,
    );
  }
  await tx.runAsync(
    `UPDATE outbox SET conflict_payload = ?
       WHERE auth_scope = ? AND table_name = ? AND entity_id = ?
         AND docs_scope_key = ?`,
    conflictPayload,
    options.authScope,
    table,
    key,
    scopeKey,
  );
}

async function upsertDocsMembershipAsync(
  tx: DocsSqliteAsyncTransaction,
  options: DocsSyncPromotionOptions,
  scopeKey: string,
  workspaceId: string | undefined,
  table: string,
  key: string,
  state: string,
  now: string,
): Promise<void> {
  if (!workspaceId) return;
  const scopeMeta = options.scopes?.find(
    (scope) => scope.workspace_id === workspaceId
      && (scope.project_id ?? null) === (options.projectId ?? null),
  );
  await tx.runAsync(
    `INSERT INTO docs_scope_membership(
       auth_scope, scope_key, scope_id, project_id, table_name, entity_key,
       state, access, read_only, updated_at
     ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
     ON CONFLICT(auth_scope, scope_key, table_name, entity_key) DO UPDATE SET
       scope_id = excluded.scope_id,
       project_id = excluded.project_id,
       state = excluded.state,
       access = excluded.access,
       read_only = excluded.read_only,
       updated_at = excluded.updated_at`,
    options.authScope,
    scopeKey,
    workspaceId,
    options.projectId ?? null,
    table,
    key,
    state,
    state === "readonly" ? "read" : scopeMeta?.access ?? null,
    state === "readonly" ? 1 : sqlBoolean(scopeMeta?.read_only),
    now,
  );
}

async function upsertDocsMembershipBatchAsync(
  tx: DocsSqliteAsyncTransaction,
  options: DocsSyncPromotionOptions,
  scopeKey: string,
  workspaceId: string | undefined,
  table: string,
  keys: readonly string[],
  state: string,
  now: string,
): Promise<void> {
  if (!workspaceId || !keys.length) return;
  const scopeMeta = options.scopes?.find(
    (scope) => scope.workspace_id === workspaceId
      && (scope.project_id ?? null) === (options.projectId ?? null),
  );
  const insert = `INSERT INTO docs_scope_membership(
       auth_scope, scope_key, scope_id, project_id, table_name, entity_key,
       state, access, read_only, updated_at
     )`;
  const conflict = `ON CONFLICT(auth_scope, scope_key, table_name, entity_key) DO UPDATE SET
       scope_id = excluded.scope_id,
       project_id = excluded.project_id,
       state = excluded.state,
       access = excluded.access,
       read_only = excluded.read_only,
       updated_at = excluded.updated_at`;
  for (let offset = 0; offset < keys.length; offset += DOCS_MULTIROW_BATCH_SIZE) {
    const batch = keys.slice(offset, offset + DOCS_MULTIROW_BATCH_SIZE);
    await executeDocsMultiRowBatch(
      tx,
      insert,
      conflict,
      batch.map((key) => [
        options.authScope,
        scopeKey,
        workspaceId,
        options.projectId ?? null,
        table,
        key,
        state,
        state === "readonly" ? "read" : scopeMeta?.access ?? null,
        state === "readonly" ? 1 : sqlBoolean(scopeMeta?.read_only),
        now,
      ]),
    );
  }
}

/**
 * Reconcile a large complete authority set without copying existing
 * membership rows into JS. The conflict predicate avoids rewriting healthy
 * rows, while a previously readonly/blocked target membership remains
 * readonly exactly as the paged snapshot path requires. Sibling scopes are
 * only read for the affected staged/stale keys by the caller and are never
 * changed here.
 */
async function upsertDocsMembershipAuthoritySetAsync(
  tx: DocsSqliteAsyncTransaction,
  options: DocsSyncPromotionOptions,
  scopeKey: string,
  workspaceId: string | undefined,
  table: string,
  ids: readonly string[],
  now: string,
): Promise<void> {
  if (!workspaceId || !ids.length) return;
  const scopeMeta = options.scopes?.find(
    (scope) => scope.workspace_id === workspaceId
      && (scope.project_id ?? null) === (options.projectId ?? null),
  );
  await tx.runAsync(
    `WITH authority(entity_key) AS (
       SELECT DISTINCT CAST(value AS TEXT) FROM json_each(?)
     ), desired AS (
       SELECT authority.entity_key,
              CASE WHEN previous.entity_key IS NOT NULL
                     AND previous.state <> 'deleted'
                     AND (previous.state <> 'active'
                       OR previous.read_only = 1
                       OR previous.access = 'read')
                   THEN 'readonly' ELSE 'active' END AS state
         FROM authority
         LEFT JOIN docs_scope_membership AS previous
           ON previous.auth_scope = ? AND previous.scope_key = ?
          AND previous.table_name = ?
          AND previous.entity_key = authority.entity_key
     )
     INSERT INTO docs_scope_membership(
       auth_scope, scope_key, scope_id, project_id, table_name, entity_key,
       state, access, read_only, updated_at
     )
     SELECT ?, ?, ?, ?, ?, desired.entity_key, desired.state,
            CASE WHEN desired.state = 'readonly' THEN 'read' ELSE ? END,
            CASE WHEN desired.state = 'readonly' THEN 1 ELSE ? END,
            ?
       FROM desired
      WHERE 1
     ON CONFLICT(auth_scope, scope_key, table_name, entity_key) DO UPDATE SET
       scope_id = excluded.scope_id,
       project_id = excluded.project_id,
       state = excluded.state,
       access = excluded.access,
       read_only = excluded.read_only,
       updated_at = excluded.updated_at
     WHERE docs_scope_membership.scope_id IS NOT excluded.scope_id
        OR docs_scope_membership.project_id IS NOT excluded.project_id
        OR docs_scope_membership.state IS NOT excluded.state
        OR docs_scope_membership.access IS NOT excluded.access
        OR docs_scope_membership.read_only IS NOT excluded.read_only`,
    JSON.stringify(ids),
    options.authScope,
    scopeKey,
    table,
    options.authScope,
    scopeKey,
    workspaceId,
    options.projectId ?? null,
    table,
    scopeMeta?.access ?? null,
    sqlBoolean(scopeMeta?.read_only),
    now,
  );
}

async function removeDocsMembershipAsync(
  tx: DocsSqliteAsyncTransaction,
  authScope: string,
  scopeKey: string,
  table: string,
  key: string,
): Promise<void> {
  await tx.runAsync(
    `DELETE FROM docs_scope_membership
       WHERE auth_scope = ? AND scope_key = ? AND table_name = ? AND entity_key = ?`,
    authScope,
    scopeKey,
    table,
    key,
  );
}

async function blockDocsMembershipAsync(
  tx: DocsSqliteAsyncTransaction,
  authScope: string,
  scopeKey: string,
  table: string,
  key: string,
  now: string,
): Promise<void> {
  await tx.runAsync(
    `UPDATE docs_scope_membership SET state = 'blocked', updated_at = ?
       WHERE auth_scope = ? AND scope_key = ? AND table_name = ? AND entity_key = ?`,
    now,
    authScope,
    scopeKey,
    table,
    key,
  );
}

async function quarantineDocsScopeAsync(
  tx: DocsSqliteAsyncTransaction,
  authScope: string,
  scope: DocsScopeSetEntry,
  mode: "revoke" | "downgrade",
  now: string,
  requestedScopeKey?: string,
  assertActive?: () => void,
): Promise<void> {
  assertActive?.();
  const scopeKey = requestedScopeKey ?? docsScopeKeyFromEntry(scope);
  advanceDocsPermissionReadEpoch();
  const membership = await loadDocsQuarantineMembershipSnapshotTx(
    tx,
    authScope,
    scopeKey,
    mode,
  );
  const outbox = await loadDocsQuarantineOutboxSnapshotTx(
    tx,
    authScope,
    scopeKey,
    DOCS_SCOPE_TABLE_NAMES,
  );
  const dirtyRows = await loadDocsDirtyRowsPagedTx(tx);
  const refs = membership.refs;
  const scopedKeys = membership.scopedKeys;
  const scopedOutboxRows = outbox.rows;
  const dirtyKeys = new Set<string>();
  for (const id of dirtyRows.nodes) dirtyKeys.add(`knowledge_nodes:${id}`);
  for (const id of dirtyRows.supertags) dirtyKeys.add(`knowledge_supertags:${id}`);
  for (const id of dirtyRows.nodeSupertags) dirtyKeys.add(`knowledge_node_supertags:${id}`);
  for (const id of dirtyRows.fieldValues) dirtyKeys.add(`knowledge_field_values:${id}`);

  for (const compound of scopedKeys) {
    assertActive?.();
    const separator = compound.indexOf(":");
    const table = compound.slice(0, separator);
    const key = compound.slice(separator + 1);
    const protectedRow = dirtyKeys.has(compound) || outbox.entityKeys.has(compound);
    const hasOtherWritableMembership = membership.otherWritableKeys.has(compound);
    if (protectedRow) {
      if (mode === "downgrade" && table === "knowledge_nodes" && !hasOtherWritableMembership) {
        await tx.runAsync(
          "UPDATE knowledge_nodes SET access = 'read', read_only = 1 WHERE id = ?",
          key,
        );
      }
      await blockDocsMembershipAsync(tx, authScope, scopeKey, table, key, now);
      continue;
    }
    if (mode === "downgrade") {
      if (table === "knowledge_nodes" && !hasOtherWritableMembership) {
        await tx.runAsync(
          "UPDATE knowledge_nodes SET access = 'read', read_only = 1 WHERE id = ?",
          key,
        );
      }
      await tx.runAsync(
        `UPDATE docs_scope_membership
            SET state = 'readonly', access = 'read', read_only = 1, updated_at = ?
          WHERE auth_scope = ? AND scope_key = ? AND table_name = ? AND entity_key = ?`,
        now,
        authScope,
        scopeKey,
        table,
        key,
      );
      continue;
    }
    await removeDocsMembershipAsync(tx, authScope, scopeKey, table, key);
    if ((refs.get(compound) ?? 0) > 1) continue;
    await deleteDocsLiveRowAsync(tx, table, key);
  }
  for (const row of scopedOutboxRows) {
    assertActive?.();
    await tx.runAsync(
      `UPDATE outbox SET retry_count = 5,
          last_error = ?, blocked_reason = ?, docs_scope_key = ?
        WHERE op_id = ?`,
      `quarantine:scope_${mode === "revoke" ? "revoked" : "downgraded"}`,
      mode === "revoke" ? "docs_scope_revoked" : "docs_scope_downgraded",
      scopeKey,
      row.op_id,
    );
  }
  advanceDocsPermissionReadEpoch();
}

type DocsBatchParams = readonly unknown[];

// One ordered wire projection for normalization, comparison and the INSERT.
const DOCS_NODE_COLUMNS = [
  "id", "workspace_id", "parent_id", "root_page_id", "project_id", "source", "access",
  "read_only", "system_key", "title", "aliases", "description", "body_json", "body_text",
  "node_type", "display_props", "query_json", "view_json", "day_date", "sort_order",
  "created_by", "updated_by", "created_at", "updated_at", "server_updated_at",
  "dirty", "conflict_payload", "archived_at",
] as const;
const DOCS_NODE_INSERT = `INSERT INTO knowledge_nodes(${DOCS_NODE_COLUMNS.join(", ")})`;
const DOCS_NODE_CONFLICT = `ON CONFLICT(id) DO UPDATE SET
       workspace_id = excluded.workspace_id,
       parent_id = excluded.parent_id,
       root_page_id = excluded.root_page_id,
       project_id = excluded.project_id,
       source = excluded.source,
       access = excluded.access,
       read_only = excluded.read_only,
       system_key = excluded.system_key,
       title = excluded.title,
       aliases = excluded.aliases,
       description = excluded.description,
       body_json = excluded.body_json,
       body_text = excluded.body_text,
       node_type = excluded.node_type,
       display_props = excluded.display_props,
       query_json = excluded.query_json,
       view_json = excluded.view_json,
       day_date = excluded.day_date,
       sort_order = excluded.sort_order,
       created_by = COALESCE(excluded.created_by, knowledge_nodes.created_by),
       created_at = COALESCE(excluded.created_at, knowledge_nodes.created_at),
       updated_by = excluded.updated_by,
       updated_at = excluded.updated_at,
       server_updated_at = excluded.server_updated_at,
       dirty = excluded.dirty,
       conflict_payload = excluded.conflict_payload,
       archived_at = excluded.archived_at`;

function docsNodeParams(
  payload: Record<string, unknown>,
  now: string,
): DocsBatchParams {
  const values = remoteDocsNodeValues(payload as unknown as DocsNode, now);
  return [
    values.id,
    values.workspaceId,
    values.parentId,
    values.rootPageId,
    values.projectId,
    values.source,
    values.access,
    sqlBoolean(values.readOnly),
    values.systemKey,
    values.title,
    sqlJson(values.aliases),
    values.description,
    sqlJson(values.bodyJson),
    values.bodyText,
    values.nodeType,
    sqlJson(values.displayProps),
    sqlJson(values.queryJson),
    sqlJson(values.viewJson),
    values.dayDate,
    values.sortOrder,
    values.createdBy,
    values.updatedBy,
    payload.created_at ?? null,
    values.updatedAt,
    values.serverUpdatedAt,
    sqlBoolean(values.dirty),
    sqlJson(values.conflictPayload),
    values.archivedAt,
  ];
}

async function upsertDocsNodeBatchAsync(
  tx: DocsSqliteAsyncTransaction,
  rows: readonly Record<string, unknown>[],
  now: string,
  progress: DocsStagingProgress,
  onProgress?: (progress: DocsStagingProgress) => void,
): Promise<void> {
  const params = rows.map((row) => docsNodeParams(row, now));
  // The caller already bounded/protected this page. Read only these <=256
  // live rows on the SAME transaction; never trust timestamps/digests alone.
  // Compare normalized SQLite values, including canonical/blank bodies and
  // the UPSERT's COALESCE semantics for omitted creator metadata.
  const cached = await tx.getAllAsync<Record<string, unknown>>(
    `SELECT ${DOCS_NODE_COLUMNS.join(", ")} FROM knowledge_nodes WHERE id IN (${params.map(() => "?").join(", ")})`,
    ...params.map((row) => row[0]),
  );
  const byId = new Map(cached.map((row) => [row.id, row]));
  const changed = params.filter((row) => {
    const prior = byId.get(row[0]);
    return !prior || DOCS_NODE_COLUMNS.some((column, index) => {
      const value = row[index];
      if (value === null && (column === "created_by" || column === "created_at")) return false;
      return prior[column] !== value;
    });
  });
  progress.unchangedNodes += params.length - changed.length;
  for (let offset = 0; offset < changed.length; offset += DOCS_MULTIROW_BATCH_SIZE) {
    const batch = changed.slice(offset, offset + DOCS_MULTIROW_BATCH_SIZE);
    await executeDocsMultiRowBatch(tx, DOCS_NODE_INSERT, DOCS_NODE_CONFLICT, batch);
    progress.nodeUpsertRows += batch.length;
    progress.nodeUpsertBatches += tx.prepareAsync ? 1 : batch.length;
    onProgress?.({ ...progress });
  }
}

async function upsertDocsNodeAsync(
  tx: DocsSqliteAsyncTransaction,
  payload: Record<string, unknown>,
  now: string,
): Promise<void> {
  await tx.runAsync(
    `${DOCS_NODE_INSERT} VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                                  ?, ?, ?, ?, ?, ?, ?, ?) ${DOCS_NODE_CONFLICT}`,
    ...docsNodeParams(payload, now),
  );
}

async function upsertDocsSupertagAsync(
  tx: DocsSqliteAsyncTransaction,
  payload: Record<string, unknown>,
  now: string,
): Promise<void> {
  await tx.runAsync(
    `INSERT INTO knowledge_supertags(
       id, workspace_id, parent_supertag_id, system_key, definition_role, name, base_type,
       description, icon, color, template_json, pinned_field_ids, config_json,
       title_template, ai_instructions, created_at, updated_at, server_updated_at,
       dirty, conflict_payload
     ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
     ON CONFLICT(id) DO UPDATE SET
       workspace_id = excluded.workspace_id,
       parent_supertag_id = excluded.parent_supertag_id,
       system_key = excluded.system_key,
       definition_role = excluded.definition_role,
       name = excluded.name,
       base_type = excluded.base_type,
       description = excluded.description,
       icon = excluded.icon,
       color = excluded.color,
       template_json = excluded.template_json,
       pinned_field_ids = excluded.pinned_field_ids,
       config_json = excluded.config_json,
       title_template = excluded.title_template,
       ai_instructions = excluded.ai_instructions,
       updated_at = excluded.updated_at,
       server_updated_at = excluded.server_updated_at,
       dirty = excluded.dirty,
       conflict_payload = excluded.conflict_payload`,
    payload.id,
    payload.workspace_id ?? null,
    payload.parent_supertag_id ?? null,
    payload.system_key ?? null,
    payload.definition_role ?? "label",
    payload.name ?? "",
    payload.base_type ?? null,
    payload.description ?? null,
    payload.icon ?? null,
    payload.color ?? null,
    sqlJson(payload.template_json),
    sqlJson(payload.pinned_field_ids ?? []),
    sqlJson(payload.config_json),
    payload.title_template ?? null,
    payload.ai_instructions ?? null,
    payload.created_at ?? now,
    payload.updated_at ?? now,
    payload.updated_at ?? now,
    sqlBoolean(false),
    null,
  );
}

async function upsertDocsFieldAsync(
  tx: DocsSqliteAsyncTransaction,
  payload: Record<string, unknown>,
  now: string,
): Promise<void> {
  await tx.runAsync(
    `INSERT INTO knowledge_fields(
       id, workspace_id, supertag_id, system_key, name, field_type, required,
       options_json, default_value_json, sort_order, created_at, updated_at
     ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
     ON CONFLICT(id) DO UPDATE SET
       workspace_id = excluded.workspace_id,
       supertag_id = excluded.supertag_id,
       system_key = excluded.system_key,
       name = excluded.name,
       field_type = excluded.field_type,
       required = excluded.required,
       options_json = excluded.options_json,
       default_value_json = excluded.default_value_json,
       sort_order = excluded.sort_order,
       created_at = excluded.created_at,
       updated_at = excluded.updated_at`,
    payload.id,
    payload.workspace_id ?? null,
    payload.supertag_id ?? null,
    payload.system_key ?? null,
    payload.name ?? "",
    payload.field_type ?? "text",
    sqlBoolean(Boolean(payload.required)),
    sqlJson(payload.options_json),
    sqlJson(payload.default_value_json),
    payload.sort_order ?? null,
    payload.created_at ?? now,
    payload.updated_at ?? now,
  );
}

async function upsertDocsSupertagFieldAsync(
  tx: DocsSqliteAsyncTransaction,
  payload: Record<string, unknown>,
): Promise<void> {
  await tx.runAsync(
    `INSERT INTO knowledge_supertag_fields(
       supertag_id, field_id, sort_order, required, show_in_template, optional, created_at
     ) VALUES (?, ?, ?, ?, ?, ?, ?)
     ON CONFLICT(supertag_id, field_id) DO UPDATE SET
       sort_order = excluded.sort_order,
       required = excluded.required,
       show_in_template = excluded.show_in_template,
       optional = excluded.optional,
       created_at = excluded.created_at`,
    payload.supertag_id,
    payload.field_id,
    payload.sort_order ?? null,
    sqlBoolean(Boolean(payload.required)),
    sqlBoolean(Boolean(payload.show_in_template)),
    sqlBoolean(Boolean(payload.optional)),
    payload.created_at ?? null,
  );
}

async function upsertDocsNodeSupertagAsync(
  tx: DocsSqliteAsyncTransaction,
  payload: Record<string, unknown>,
): Promise<void> {
  await tx.runAsync(
    `INSERT INTO knowledge_node_supertags(
       node_id, supertag_id, created_at, updated_at, server_updated_at,
       dirty, conflict_payload, created_by
     ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
     ON CONFLICT(node_id, supertag_id) DO UPDATE SET
       created_at = excluded.created_at,
       updated_at = excluded.updated_at,
       server_updated_at = excluded.server_updated_at,
       dirty = excluded.dirty,
       conflict_payload = excluded.conflict_payload,
       created_by = excluded.created_by`,
    payload.node_id,
    payload.supertag_id,
    payload.created_at ?? null,
    payload.updated_at ?? payload.created_at ?? null,
    payload.updated_at ?? payload.created_at ?? null,
    sqlBoolean(false),
    null,
    payload.created_by ?? null,
  );
}

async function upsertDocsFieldValueAsync(
  tx: DocsSqliteAsyncTransaction,
  payload: Record<string, unknown>,
  now: string,
): Promise<void> {
  await tx.runAsync(
    `INSERT INTO knowledge_field_values(
       node_id, field_id, value_json, value_text, value_number, value_datetime,
       target_node_id, updated_at, server_updated_at, dirty, conflict_payload, updated_by
     ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
     ON CONFLICT(node_id, field_id) DO UPDATE SET
       value_json = excluded.value_json,
       value_text = excluded.value_text,
       value_number = excluded.value_number,
       value_datetime = excluded.value_datetime,
       target_node_id = excluded.target_node_id,
       updated_at = excluded.updated_at,
       server_updated_at = excluded.server_updated_at,
       dirty = excluded.dirty,
       conflict_payload = excluded.conflict_payload,
       updated_by = excluded.updated_by`,
    payload.node_id,
    payload.field_id,
    sqlJson(payload.value_json),
    payload.value_text ?? null,
    payload.value_number ?? null,
    payload.value_datetime ?? null,
    payload.target_node_id ?? null,
    payload.updated_at ?? now,
    payload.updated_at ?? now,
    sqlBoolean(false),
    null,
    payload.updated_by ?? null,
  );
}

async function upsertDocsPlacementAsync(
  tx: DocsSqliteAsyncTransaction,
  payload: Record<string, unknown>,
): Promise<void> {
  await tx.runAsync(
    `INSERT INTO knowledge_node_placements(
       id, node_id, parent_node_id, sort_order, collapsed, created_by, created_at
     ) VALUES (?, ?, ?, ?, ?, ?, ?)
     ON CONFLICT(id) DO UPDATE SET
       node_id = excluded.node_id,
       parent_node_id = excluded.parent_node_id,
       sort_order = excluded.sort_order,
       collapsed = excluded.collapsed,
       created_by = excluded.created_by,
       created_at = excluded.created_at`,
    payload.id,
    payload.node_id,
    payload.parent_node_id,
    payload.sort_order ?? null,
    sqlBoolean(Boolean(payload.collapsed)),
    payload.created_by ?? null,
    payload.created_at ?? null,
  );
}

async function upsertDocsEdgeAsync(
  tx: DocsSqliteAsyncTransaction,
  payload: Record<string, unknown>,
): Promise<void> {
  await tx.runAsync(
    `INSERT INTO knowledge_edges(
       id, source_node_id, target_node_id, relation_type, confidence, created_by, created_at
     ) VALUES (?, ?, ?, ?, ?, ?, ?)
     ON CONFLICT(id) DO UPDATE SET
       source_node_id = excluded.source_node_id,
       target_node_id = excluded.target_node_id,
       relation_type = excluded.relation_type,
       confidence = excluded.confidence,
       created_by = excluded.created_by,
       created_at = excluded.created_at`,
    payload.id,
    payload.source_node_id,
    payload.target_node_id,
    payload.relation_type ?? null,
    payload.confidence ?? null,
    payload.created_by ?? null,
    payload.created_at ?? null,
  );
}

type DocsInitialSnapshotChunkStart = {
  mode: "start" | "resume";
};

/**
 * Chunk commits are restricted to a complete first snapshot and a local Docs
 * database that is empty apart from the validated page-one root bootstrap.
 * In that case there are no prior scoped rows to evict, quarantine, or
 * reconcile. The persisted ready run already owns the immutable authority,
 * scopes, and finalize metadata needed by a later resume.
 */
async function inspectDocsInitialSnapshotChunkStart(
  tx: DocsSqliteAsyncTransaction,
  options: DocsSyncPromotionOptions,
  tableNames: readonly string[],
  scopeKey: string,
): Promise<DocsInitialSnapshotChunkStart | null> {
  const run = await tx.getFirstAsync<{
    state: string;
    scope_key: string;
    pending_json: unknown;
    force: unknown;
  }>(
    `SELECT state, scope_key, pending_json, force
       FROM docs_sync_runs WHERE run_id = ? AND auth_scope = ?`,
    options.runId,
    options.authScope,
  );
  if (!run || run.scope_key !== scopeKey) return null;
  const runState = run.state;
  if (runState === "promoting") {
    if (!options.resumePromotion || options.force || sqliteBoolean(run.force)) {
      throw new Error("Docs promotion requires persisted run resume selection");
    }
    if (!options.finalize || !options.scopes?.length || !options.finalize.serverTime) {
      throw new Error("Docs promotion resume metadata is incomplete");
    }
    let pending: unknown;
    try {
      pending = typeof run.pending_json === "string" ? JSON.parse(run.pending_json) : run.pending_json;
    } catch { throw new Error("Docs promotion resume state is invalid"); }
    if (!Array.isArray(pending) || pending.length > 0) {
      throw new Error("Docs promotion resume state is not ready");
    }
    return { mode: "resume" };
  }
  if (options.resumePromotion || runState !== "ready" || options.force || sqliteBoolean(run.force)) return null;
  let pending: unknown;
  try {
    pending = typeof run.pending_json === "string" ? JSON.parse(run.pending_json) : run.pending_json;
  } catch { return null; }
  if (!Array.isArray(pending) || pending.length > 0) return null;

  const finalize = options.finalize;
  if (!finalize || !finalize.scopeDigest || !finalize.scopeRevision || !finalize.scopeRevisionKey
    || !finalize.scopeDigestKey || !finalize.lastPulledKey || !finalize.scopesKey
    || !finalize.workspaceKey || !finalize.workspaceId || !options.scopes?.length
    || tableNames.some((table) => !finalize.digestKeys[table]
      || !finalize.digestByTable[table] || options.authoritative[table]?.ids == null)) return null;
  const workspaceId = finalize.workspaceId;
  if (options.scopeSet && (options.scopeSet.previousScopes.length > 0
    || promotionScopeSignature(options.scopeSet.newScopes) !== promotionScopeSignature(options.scopes))) return null;
  if (tableNames.some((table) => {
    const ids = options.authoritative[table]?.ids;
    return ids == null || new Set(ids).size !== ids.length;
  })) return null;
  const largeAuthority = tableNames.some((table) =>
    (options.authoritative[table]?.ids?.length ?? 0) >= DOCS_AUTHORITATIVE_MEMBERSHIP_SET_THRESHOLD);
  if (!largeAuthority) return null;

  // Root-first sync may have committed the exact page-one root prefix before
  // promotion so the workspace can render immediately. Accept only those
  // staged root IDs in the requested target scope; any other membership keeps
  // this run on the atomic path.
  const stagedRootRows = await tx.getAllAsync<{ entity_key: string }>(
    `SELECT entity_key FROM docs_sync_staging
      WHERE run_id = ? AND auth_scope = ? AND table_name = 'knowledge_nodes'
        AND is_tombstone = 0
        AND json_extract(payload_json, '$.node_type') = 'node'
        AND json_extract(payload_json, '$.parent_id') IS NULL
        AND json_extract(payload_json, '$.archived_at') IS NULL
      ORDER BY entity_key ASC`,
    options.runId,
    options.authScope,
  );
  const stagedRootIds = stagedRootRows.map((row) => row.entity_key);
  const stagedRootJson = JSON.stringify(stagedRootIds);
  const otherMembership = await tx.getFirstAsync<{ present: number }>(
    `SELECT 1 AS present FROM docs_scope_membership
      WHERE NOT (auth_scope = ? AND scope_key = ? AND table_name = 'knowledge_nodes'
        AND entity_key IN (SELECT CAST(value AS TEXT) FROM json_each(?))) LIMIT 1`,
    options.authScope,
    scopeKey,
    stagedRootJson,
  );
  if (otherMembership) return null;
  const rootMembershipRows = stagedRootIds.length
    ? await tx.getAllAsync<{
      entity_key: string;
      scope_id: string | null;
      project_id: string | null;
      state: string;
      access: string | null;
      read_only: unknown;
    }>(
      `SELECT entity_key, scope_id, project_id, state, access, read_only
         FROM docs_scope_membership
        WHERE auth_scope = ? AND scope_key = ? AND table_name = 'knowledge_nodes'
          AND entity_key IN (SELECT CAST(value AS TEXT) FROM json_each(?))`,
      options.authScope,
      scopeKey,
      stagedRootJson,
    )
    : [];
  if (rootMembershipRows.some((row) =>
    row.scope_id !== workspaceId
      || (row.project_id ?? null) !== (options.projectId ?? null)
      || !["active", "readonly"].includes(row.state))) return null;
  const priorOutbox = await tx.getFirstAsync<{ present: number }>(
    `SELECT 1 AS present FROM outbox
      WHERE table_name IN (${tableNames.map(() => "?").join(", ")}) LIMIT 1`,
    ...tableNames,
  );
  if (priorOutbox) return null;

  // A missing membership projection can coexist with orphaned or legacy live
  // rows. Only the exact root rows above may already be live; every other Docs
  // live table and every unrelated node must be empty.
  const liveTables = [
    "knowledge_supertags", "knowledge_node_supertags",
    "knowledge_supertag_fields", "knowledge_fields", "knowledge_field_values",
    "knowledge_node_placements", "knowledge_edges",
  ];
  for (const table of liveTables) {
    if (await tx.getFirstAsync<{ present: number }>(`SELECT 1 AS present FROM ${table} LIMIT 1`)) return null;
  }
  if (rootMembershipRows.length) {
    const rootLiveRows = await tx.getAllAsync<{ id: string }>(
      `SELECT id FROM knowledge_nodes
        WHERE id IN (SELECT CAST(value AS TEXT) FROM json_each(?))
          AND workspace_id = ? AND project_id IS ? AND parent_id IS NULL
          AND archived_at IS NULL AND dirty = 0`,
      JSON.stringify(rootMembershipRows.map((row) => row.entity_key)),
      workspaceId,
      options.projectId ?? null,
    );
    const liveNodeCount = await tx.getFirstAsync<{ count: number }>(
      "SELECT COUNT(*) AS count FROM knowledge_nodes",
    );
    if (rootLiveRows.length !== rootMembershipRows.length
      || Number(liveNodeCount?.count ?? 0) !== rootMembershipRows.length) return null;
  } else if (await tx.getFirstAsync<{ present: number }>("SELECT 1 AS present FROM knowledge_nodes LIMIT 1")) {
    return null;
  }

  const receiptKeys = [
    finalize.scopeDigestKey,
    finalize.scopeRevisionKey,
    finalize.lastPulledKey,
    finalize.scopesKey,
    finalize.workspaceKey,
    ...tableNames.map((table) => finalize.digestKeys[table]),
  ];
  // applyRemoteDocsRootBootstrapRows uses the unsuffixed workspace marker.
  // It is the only pre-finalization sync_state row permitted, and only when
  // the matching staged roots and their live memberships are present.
  const rootWorkspaceKey = `docs_workspace:v2:${options.authScope.slice("auth:".length)}`;
  const bootstrapReceiptKeys = [...new Set([...receiptKeys, rootWorkspaceKey])];
  const priorReceiptRows = await tx.getAllAsync<{ table_name: string; cursor: string | null }>(
    `SELECT table_name, cursor FROM sync_state
      WHERE table_name IN (${bootstrapReceiptKeys.map(() => "?").join(", ")})`,
    ...bootstrapReceiptKeys,
  );
  if (priorReceiptRows.some((row) =>
    row.table_name !== rootWorkspaceKey || row.cursor !== workspaceId)) return null;
  if ((rootMembershipRows.length > 0) !== (priorReceiptRows.length > 0)) return null;

  let totalStaged = 0;
  for (const table of tableNames) {
    options.assertActive?.();
    const ids = options.authoritative[table]?.ids;
    if (!ids) return null;
    const count = await tx.getFirstAsync<{ count: number }>(
      `SELECT COUNT(*) AS count FROM docs_sync_staging
        WHERE run_id = ? AND auth_scope = ? AND table_name = ? AND is_tombstone = 0`,
      options.runId,
      options.authScope,
      table,
    );
    if (Number(count?.count ?? 0) !== ids.length) return null;
    const missingAuthorityRow = ids.length
      ? await tx.getFirstAsync<{ present: number }>(
        `SELECT 1 AS present FROM json_each(?) AS authority
          WHERE NOT EXISTS (
            SELECT 1 FROM docs_sync_staging AS staged
             WHERE staged.run_id = ? AND staged.auth_scope = ? AND staged.table_name = ?
               AND staged.entity_key = CAST(authority.value AS TEXT)
          ) LIMIT 1`,
        JSON.stringify(ids),
        options.runId,
        options.authScope,
        table,
      )
      : null;
    if (missingAuthorityRow) return null;
    totalStaged += ids.length;
  }
  const allStaged = await tx.getFirstAsync<{ count: number }>(
    "SELECT COUNT(*) AS count FROM docs_sync_staging WHERE run_id = ? AND auth_scope = ?",
    options.runId,
    options.authScope,
  );
  if (Number(allStaged?.count ?? 0) !== totalStaged
    || totalStaged < DOCS_AUTHORITATIVE_MEMBERSHIP_SET_THRESHOLD) return null;

  await tx.runAsync(
    `UPDATE docs_sync_runs SET state = 'promoting', updated_at = ?
      WHERE run_id = ? AND auth_scope = ? AND scope_key = ? AND state = 'ready'`,
    finalize.serverTime,
    options.runId,
    options.authScope,
    scopeKey,
  );
  return { mode: "start" };
}

async function applyDocsInitialSnapshotChunkTx(
  tx: DocsSqliteAsyncTransaction,
  options: DocsSyncPromotionOptions,
  rows: readonly RawDocsStaging[],
  now: string,
  workspaceId: string | undefined,
  scopeKey: string,
  scopeMeta: NonNullable<DocsSyncPromotionOptions["scopes"]>[number] | undefined,
  progress: DocsStagingProgress,
): Promise<void> {
  const keyRows = rows.map((row) => ({ table_name: row.table_name, entity_key: row.entity_key }));
  const keysByTable = collectDocsPromotionKeys(keyRows, new Map());
  const membership = await loadDocsMembershipSnapshotForKeysTx(
    tx, options.authScope, scopeKey, scopeMeta, keysByTable, options.assertActive,
  );
  const outbox = await loadDocsScopedOutboxProtectionTx(
    tx, options.authScope, scopeKey, DOCS_SCOPE_TABLE_NAMES, keysByTable,
  );
  const dirty = await loadDocsDirtyRowsForKeysTx(tx, keysByTable);
  const isProtected = (table: string, key: string): boolean =>
    outbox.get(table)?.has(key) === true
    || (table === "knowledge_nodes" && dirty.nodes.has(key))
    || (table === "knowledge_supertags" && dirty.supertags.has(key))
    || (table === "knowledge_node_supertags" && dirty.nodeSupertags.has(key))
    || (table === "knowledge_field_values" && dirty.fieldValues.has(key));
  const writes = new Map<string, Map<string, string[]>>();
  const nodeRows: Record<string, unknown>[] = [];
  const simpleRows: DocsSyncStagedRow[] = [];

  for (const row of rows) {
    options.assertActive?.();
    const payload = decodeDocsSqlJson<Record<string, unknown> | null>(row.payload_json, null) ?? {};
    const staged: DocsSyncStagedRow = {
      tableName: row.table_name,
      entityKey: row.entity_key,
      payload,
      isTombstone: sqliteBoolean(row.is_tombstone),
    };
    const key = staged.entityKey || docsCompositeKey(payload);
    if (!key) continue;
    if (isProtected(staged.tableName, key)) {
      advanceDocsPermissionReadEpoch();
      const cached = staged.tableName === "knowledge_nodes"
        ? await tx.getFirstAsync<{ access: string | null; read_only: number | null }>(
          "SELECT access, read_only FROM knowledge_nodes WHERE id = ?", key,
        ) : null;
      const state = !staged.isTombstone && staged.tableName === "knowledge_nodes"
        && preservedDocsNodeWritable(options, scopeKey, payload,
          cached ? { access: cached.access, readOnly: cached.read_only !== 0 } : null)
        ? "active" : "blocked";
      await upsertDocsMembershipAsync(tx, options, scopeKey, workspaceId, staged.tableName, key, state, now);
      await setDocsConflictAsync(tx, options, scopeKey, staged.tableName, key, payload);
      continue;
    }
    if (staged.isTombstone || payload.deleted === true) {
      advanceDocsPermissionReadEpoch();
      await removeDocsMembershipAsync(tx, options.authScope, scopeKey, staged.tableName, key);
      if ((membership.refs.get(`${staged.tableName}:${key}`) ?? 0) <= 1) {
        await deleteDocsLiveRowAsync(tx, staged.tableName, key);
      }
      continue;
    }

    const state = staged.tableName === "knowledge_nodes" && membership.readonlyNodes.has(key)
      ? "readonly" : "active";
    const byState = writes.get(staged.tableName) ?? new Map<string, string[]>();
    const stateKeys = byState.get(state) ?? [];
    stateKeys.push(key);
    byState.set(state, stateKeys);
    writes.set(staged.tableName, byState);
    if (staged.tableName === "knowledge_nodes") {
      nodeRows.push(state === "readonly" ? { ...payload, access: "read", read_only: true } : payload);
    } else {
      simpleRows.push(staged);
    }
  }

  for (const [table, byState] of writes) {
    for (const [state, ids] of byState) {
      await upsertDocsMembershipBatchAsync(tx, options, scopeKey, workspaceId, table, ids, state, now);
    }
  }
  if (nodeRows.length) await upsertDocsNodeBatchAsync(tx, nodeRows, now, progress);
  for (const row of simpleRows) {
    const payload = row.payload ?? {};
    const key = row.entityKey || docsCompositeKey(payload);
    if (!key) continue;
    if (row.tableName === "knowledge_supertags") await upsertDocsSupertagAsync(tx, payload, now);
    else if (row.tableName === "knowledge_fields") await upsertDocsFieldAsync(tx, payload, now);
    else if (row.tableName === "knowledge_supertag_fields") await upsertDocsSupertagFieldAsync(tx, payload);
    else if (row.tableName === "knowledge_node_supertags") await upsertDocsNodeSupertagAsync(tx, payload);
    else if (row.tableName === "knowledge_field_values") await upsertDocsFieldValueAsync(tx, payload, now);
    else if (row.tableName === "knowledge_node_placements") await upsertDocsPlacementAsync(tx, payload);
    else if (row.tableName === "knowledge_edges") await upsertDocsEdgeAsync(tx, payload);
  }

  for (const table of DOCS_SCOPE_TABLE_NAMES) {
    const ids = rows.filter((row) => row.table_name === table).map((row) => row.entity_key);
    if (!ids.length) continue;
    await tx.runAsync(
      `DELETE FROM docs_sync_staging WHERE run_id = ? AND auth_scope = ? AND table_name = ?
        AND entity_key IN (SELECT CAST(value AS TEXT) FROM json_each(?))`,
      options.runId,
      options.authScope,
      table,
      JSON.stringify(ids),
    );
  }
  progress.rowsRead += rows.length;
  progress.batchesRead += 1;
  progress.rowsApplied += rows.length;
}

async function promoteDocsEmptyInitialSnapshotInChunks(
  options: DocsSyncPromotionOptions,
  tableNames: readonly string[],
  scopeKey: string,
  workspaceId: string | undefined,
): Promise<DocsSyncPromotionTelemetry | null> {
  const now = new Date().toISOString();
  const start = await withForegroundYieldingDocsExclusiveTransaction((rawTx) =>
    withDocsPreparedWrites(rawTx, (tx) =>
      inspectDocsInitialSnapshotChunkStart(tx, options, tableNames, scopeKey)),
    options.assertActive,
    options.onSqliteProgress,
  );
  if (!start) {
    if (options.resumePromotion) throw new Error("Docs promotion resume state is unavailable");
    return null;
  }
  if (start.mode === "resume" && !options.resumePromotion) {
    throw new Error("Docs promotion requires persisted run resume selection");
  }
  options.onPromotionRevalidation?.({
    path: "full_fallback",
    reason: start.mode === "resume" ? "resuming_promotion" : "empty_cache_initial_snapshot",
  });

  const scopeMeta = options.scopes?.find((scope) => scope.workspace_id === workspaceId
    && (scope.project_id ?? null) === (options.projectId ?? null));
  const progress: DocsStagingProgress = {
    rowsRead: 0, batchesRead: 0, rowsApplied: 0,
    nodeUpsertRows: 0, nodeUpsertBatches: 0, unchangedNodes: 0,
  };
  let maxBatchSize = 0;
  // An empty-cache bootstrap may run hundreds of local transactions. Keep
  // the local permission fence on each chunk, but revalidate independent
  // canonical media reads at the bootstrap boundary, not on every insert.
  advanceDocsPermissionReadEpoch();
  try {
    while (true) {
      options.assertActive?.();
      const chunkResult = await withForegroundYieldingDocsExclusiveTransaction((rawTx) =>
        withDocsPreparedWrites(rawTx, async (tx) => {
          const run = await tx.getFirstAsync<{ state: string; scope_key: string }>(
            "SELECT state, scope_key FROM docs_sync_runs WHERE run_id = ? AND auth_scope = ?",
            options.runId,
            options.authScope,
          );
          if (!run || run.state !== "promoting" || run.scope_key !== scopeKey) {
            throw new Error("Docs promotion persisted chunk state changed");
          }
          const order = tableNames.map((table, index) => `WHEN '${table}' THEN ${index}`).join(" ");
          const rows = await tx.getAllAsync<RawDocsStaging>(
            `SELECT table_name, entity_key, payload_json, is_tombstone
               FROM docs_sync_staging WHERE run_id = ? AND auth_scope = ?
              ORDER BY CASE table_name ${order} ELSE ${tableNames.length} END, entity_key ASC
              LIMIT ${DOCS_STAGED_PROMOTION_BATCH_SIZE}`,
            options.runId,
            options.authScope,
          );
          if (!rows.length) {
            options.onPromotionPhase?.("finalizing");
            await finalizeDocsSyncRunTx(tx, options);
            return { done: true as const, rows: 0 };
          }
          options.onPromotionPhase?.("membership_snapshot");
          advanceDocsPermissionReadEpoch(false);
          options.onPromotionPhase?.("protection");
          options.onPromotionPhase?.("staging");
          await applyDocsInitialSnapshotChunkTx(
            tx, options, rows, now, workspaceId, scopeKey, scopeMeta, progress,
          );
          return { done: false as const, rows: rows.length };
        }),
        options.assertActive,
        options.onSqliteProgress,
      );
      advanceDocsPermissionReadEpoch(false);
      if (chunkResult.done) break;
      maxBatchSize = Math.max(maxBatchSize, chunkResult.rows);
      options.onStagingProgress?.({ ...progress });
      options.assertActive?.();
    }
  } finally {
    advanceDocsPermissionReadEpoch();
  }
  return {
    source: "staging",
    rowsRead: progress.rowsRead,
    batches: progress.batchesRead,
    maxBatchSize,
  };
}

async function promoteDocsSyncRunAsync(
  options: DocsSyncPromotionOptions,
): Promise<DocsSyncPromotionTelemetry> {
  const now = new Date().toISOString();
  const tableNames = [...DOCS_SCOPE_TABLE_NAMES];
  const scopeKey = options.scopeKey
    ?? `${options.scopeId ?? "personal"}|project:${options.projectId ?? ""}`;
  const workspaceId = options.scopeId
    ?? options.authoritative.knowledge_nodes?.scopeId
    ?? options.authoritative.knowledge_supertags?.scopeId
    ?? options.authoritative.knowledge_fields?.scopeId;
  const hasLargeAuthority = tableNames.some((table) =>
    (options.authoritative[table]?.ids?.length ?? 0) >= DOCS_AUTHORITATIVE_MEMBERSHIP_SET_THRESHOLD);
  if (options.resumePromotion || (!options.validatedIncremental && hasLargeAuthority)) {
    const chunkedInitialSnapshot = await promoteDocsEmptyInitialSnapshotInChunks(
      options, tableNames, scopeKey, workspaceId,
    );
    if (chunkedInitialSnapshot) return chunkedInitialSnapshot;
  }
  const membershipScopeMeta = options.scopes?.find(
    (scope) => scope.workspace_id === workspaceId
      && (scope.project_id ?? null) === (options.projectId ?? null),
  );
  options.onPromotionPhase?.("building_sets");
  let authoritativeByTable = options.validatedIncremental
    ? new Map<string, Set<string>>()
    : await buildDocsAuthoritativeSets(
        options.authoritative,
        tableNames,
        options.assertActive,
      );

  const stagingProgress: DocsStagingProgress = {
    rowsRead: 0, batchesRead: 0, rowsApplied: 0,
    nodeUpsertRows: 0, nodeUpsertBatches: 0, unchangedNodes: 0,
  };
  let permissionsProjected = false;
  const telemetry = await withForegroundYieldingDocsExclusiveTransaction((rawTx) =>
    withDocsPreparedWrites(rawTx, async (tx) => {
    options.onPromotionPhase?.("unchanged_receipt");
    if (await tryFinalizeUnchangedDocsRunTx(tx, options, tableNames)) {
      options.onPromotionRevalidation?.({ path: "unchanged_receipt", reason: "unchanged_receipt" });
      return { source: "staging" as const, rowsRead: 0, batches: 0, maxBatchSize: 0 };
    }
    const revalidation = await canPromoteValidatedIncrementalTx(tx, options, tableNames);
    const incrementalPromotion = revalidation.accepted;
    options.onPromotionRevalidation?.({
      path: incrementalPromotion ? "validated_incremental" : "full_fallback",
      reason: revalidation.reason,
    });
    // Missing authority for one table means retain that table's prior
    // membership; it does not require reading every account membership row.
    // Reconcile only tables with an explicit authority array and use targeted
    // snapshots for staged/stale keys so partial fallback remains safe.
    const optimizedAuthorityFallback = !incrementalPromotion && hasLargeAuthority;
    if (options.validatedIncremental && !incrementalPromotion) {
      // A receipt changed while this run was staged. Fall back to the exact
      // authoritative reconciliation path instead of trusting the delta.
      authoritativeByTable = await buildDocsAuthoritativeSets(
        options.authoritative,
        tableNames,
        options.assertActive,
      );
    }
    advanceDocsPermissionReadEpoch();
    // Everything below, including the protection snapshot, runs on the same
    permissionsProjected = true;
    // native transaction object.  No Drizzle query is allowed to observe or
    // mutate the promotion while it is in flight.
    options.onPromotionPhase?.("membership_snapshot");
    let staleByTable = new Map<string, Set<string>>();
    let stagedKeyRows: Array<{ table_name: string; entity_key: string }> = [];
    let affectedKeysByTable: DocsPromotionKeysByTable | undefined;
    let stagedKeysByTable = new Map<string, Set<string>>();
    let membershipSnapshot: Awaited<ReturnType<typeof loadDocsMembershipSnapshotTx>>;
    if (incrementalPromotion || optimizedAuthorityFallback) {
      staleByTable = await findStaleDocsMembershipKeysTx(tx, options, tableNames);
      stagedKeyRows = await tx.getAllAsync<{ table_name: string; entity_key: string }>(
        `SELECT table_name, entity_key FROM docs_sync_staging
          WHERE run_id = ? AND auth_scope = ? ORDER BY table_name, entity_key`,
        options.runId,
        options.authScope,
      );
      stagedKeysByTable = new Map();
      for (const row of stagedKeyRows) {
        const bucket = stagedKeysByTable.get(row.table_name) ?? new Set<string>();
        bucket.add(row.entity_key);
        stagedKeysByTable.set(row.table_name, bucket);
      }
      affectedKeysByTable = new Map();
      for (const [table, keys] of stagedKeysByTable) {
        affectedKeysByTable.set(table, new Set(keys));
      }
      for (const [table, keys] of staleByTable) {
        const bucket = affectedKeysByTable.get(table) ?? new Set<string>();
        for (const key of keys) bucket.add(key);
        affectedKeysByTable.set(table, bucket);
      }
      const membershipKeysByTable = collectDocsPromotionKeys(stagedKeyRows, staleByTable);
      membershipSnapshot = await loadDocsMembershipSnapshotForKeysTx(
        tx,
        options.authScope,
        scopeKey,
        membershipScopeMeta,
        membershipKeysByTable,
        options.assertActive,
      );
    } else {
      membershipSnapshot = await loadDocsMembershipSnapshotTx(
        tx,
        options.authScope,
        scopeKey,
        membershipScopeMeta,
        options.assertActive,
        { workspace_id: workspaceId, project_id: options.projectId ?? null },
      );
      for (const table of tableNames) {
        const ids = authoritativeByTable.get(table);
        if (!ids) continue;
        const stale = new Set(
          [...(membershipSnapshot.scoped.get(table) ?? [])].filter((key) => !ids.has(key)),
        );
        if (stale.size) staleByTable.set(table, stale);
      }
    }
    options.onPromotionPhase?.("protection");
    const outboxProtection = await loadDocsScopedOutboxProtectionTx(
      tx,
      options.authScope,
      scopeKey,
      tableNames,
      affectedKeysByTable,
    );
    const dirty = (incrementalPromotion || optimizedAuthorityFallback) && affectedKeysByTable
      ? await loadDocsDirtyRowsForKeysTx(tx, affectedKeysByTable)
      : await loadDocsDirtyRowsPagedTx(tx);
    const isProtected = (table: string, key: string): boolean => {
      if (outboxProtection.get(table)?.has(key)) return true;
      if (table === "knowledge_nodes" && dirty.nodes.has(key)) return true;
      if (table === "knowledge_supertags" && dirty.supertags.has(key)) return true;
      if (table === "knowledge_node_supertags" && dirty.nodeSupertags.has(key)) return true;
      if (table === "knowledge_field_values" && dirty.fieldValues.has(key)) return true;
      return false;
    };

    const membershipRefs = membershipSnapshot.refs;
    const newerReadonlyNodes = membershipSnapshot.readonlyNodes;
    const scopedMembership = membershipSnapshot.scoped;
    const membershipNeedsUpsert = membershipSnapshot.needsUpsert;
    const ensureMembership = (table: string, key: string): void => {
      const scopeBucket = scopedMembership.get(table) ?? new Set<string>();
      if (scopeBucket.has(key)) return;
      scopeBucket.add(key);
      scopedMembership.set(table, scopeBucket);
      const refKey = `${table}:${key}`;
      membershipRefs.set(refKey, (membershipRefs.get(refKey) ?? 0) + 1);
    };
    const removeMembership = (table: string, key: string): void => {
      const scopeBucket = scopedMembership.get(table);
      if (!scopeBucket?.has(key)) return;
      scopeBucket.delete(key);
      staleByTable.get(table)?.delete(key);
      const refKey = `${table}:${key}`;
      const count = (membershipRefs.get(refKey) ?? 1) - 1;
      if (count > 0) membershipRefs.set(refKey, count);
      else membershipRefs.delete(refKey);
    };
    const authoritativeIds = (table: string): Set<string> | null =>
      authoritativeByTable.get(table) ?? null;

    const upsertMembership = async (
      table: string,
      key: string,
      state = "active",
    ): Promise<void> => {
      if (table === "knowledge_nodes" && newerReadonlyNodes.has(key) && state === "active") state = "readonly";
      await upsertDocsMembershipAsync(
        tx,
        options,
        scopeKey,
        workspaceId,
        table,
        key,
        state,
        now,
      );
    };
    const upsertMembershipBatch = async (
      table: string,
      keys: readonly string[],
      state = "active",
    ): Promise<void> => {
      if (table === "knowledge_nodes" && state === "active" && keys.some((key) => newerReadonlyNodes.has(key))) {
        const readonly = keys.filter((key) => newerReadonlyNodes.has(key));
        await upsertMembershipBatch(table, readonly, "readonly");
        keys = keys.filter((key) => !newerReadonlyNodes.has(key));
      }
      const existing = scopedMembership.get(table) ?? new Set<string>();
      const refresh = membershipNeedsUpsert.get(table) ?? new Set<string>();
      const keysToWrite = keys.filter((key) => !existing.has(key) || refresh.has(key));
      await upsertDocsMembershipBatchAsync(
        tx,
        options,
        scopeKey,
        workspaceId,
        table,
        keysToWrite,
        state,
        now,
      );
      await forEachDocsPromotionChunk(keys, (key) => {
        ensureMembership(table, key);
        refresh.delete(key);
      }, options.assertActive);
    };
    const removeMembershipTx = (table: string, key: string): Promise<void> =>
      removeDocsMembershipAsync(tx, options.authScope, scopeKey, table, key);
    const blockMembershipTx = (table: string, key: string): Promise<void> =>
      blockDocsMembershipAsync(tx, options.authScope, scopeKey, table, key, now);
    const setConflict = (
      table: string,
      key: string,
      payload: unknown,
    ): Promise<void> => setDocsConflictAsync(tx, options, scopeKey, table, key, payload);

    if (optimizedAuthorityFallback) {
      for (const table of tableNames) {
        const ids = options.authoritative[table]?.ids;
        if (!ids?.length) continue;
        await upsertDocsMembershipAuthoritySetAsync(
          tx, options, scopeKey, workspaceId, table, ids, now,
        );
      }
    } else {
      for (const table of tableNames) {
        const ids = authoritativeIds(table);
        if (!ids) continue;
        await upsertMembershipBatch(table, [...ids]);
      }
    }

    const stagedTelemetry: DocsSyncPromotionTelemetry = {
      source: "staging",
      rowsRead: 0,
      batches: 0,
      maxBatchSize: 0,
    };

    const applyOne = async (row: DocsSyncStagedRow): Promise<void> => {
      const payload = row.tableName === "knowledge_nodes" && newerReadonlyNodes.has(row.entityKey)
        ? { ...row.payload, access: "read", read_only: true } : row.payload ?? {};
      const key = row.entityKey || docsCompositeKey(payload);
      if (!key) return;
      if (isProtected(row.tableName, key)) {
        const cached = row.tableName === "knowledge_nodes"
          ? await tx.getFirstAsync<{ access: string | null; read_only: number | null }>(
            "SELECT access, read_only FROM knowledge_nodes WHERE id = ?", key,
          ) : null;
        const state = !row.isTombstone && row.tableName === "knowledge_nodes"
          && preservedDocsNodeWritable(options, scopeKey, payload,
            cached ? { access: cached.access, readOnly: cached.read_only !== 0 } : null) ? "active" : "blocked";
        await upsertMembership(row.tableName, key, state);
        await setConflict(row.tableName, key, payload);
        return;
      }
      if (row.isTombstone || payload.deleted === true) {
        await removeMembershipTx(row.tableName, key);
        removeMembership(row.tableName, key);
        if (membershipRefs.has(`${row.tableName}:${key}`)) return;
        await deleteDocsLiveRowAsync(tx, row.tableName, key);
        return;
      }
      await upsertMembership(row.tableName, key);
      if (row.tableName === "knowledge_nodes") {
        await upsertDocsNodeAsync(tx, payload, now);
      } else if (row.tableName === "knowledge_supertags") {
        await upsertDocsSupertagAsync(tx, payload, now);
      } else if (row.tableName === "knowledge_fields") {
        await upsertDocsFieldAsync(tx, payload, now);
      } else if (row.tableName === "knowledge_supertag_fields") {
        await upsertDocsSupertagFieldAsync(tx, payload);
      } else if (row.tableName === "knowledge_node_supertags") {
        await upsertDocsNodeSupertagAsync(tx, payload);
      } else if (row.tableName === "knowledge_field_values") {
        await upsertDocsFieldValueAsync(tx, payload, now);
      } else if (row.tableName === "knowledge_node_placements") {
        await upsertDocsPlacementAsync(tx, payload);
      } else if (row.tableName === "knowledge_edges") {
        await upsertDocsEdgeAsync(tx, payload);
      }
    };

    const applyStagedRows = async (): Promise<void> => {
      for (const table of tableNames) {
        let lastEntityKey: string | null = null;
        while (true) {
          const rows: RawDocsStaging[] = lastEntityKey == null
            ? await docsTxAll<RawDocsStaging>(
              tx,
              `SELECT table_name, entity_key, payload_json, is_tombstone
                 FROM docs_sync_staging
                WHERE run_id = ? AND auth_scope = ? AND table_name = ?
                ORDER BY entity_key ASC LIMIT ${DOCS_STAGED_PROMOTION_BATCH_SIZE}`,
              options.runId,
              options.authScope,
              table,
            )
            : await docsTxAll<RawDocsStaging>(
              tx,
              `SELECT table_name, entity_key, payload_json, is_tombstone
                 FROM docs_sync_staging
                WHERE run_id = ? AND auth_scope = ? AND table_name = ?
                  AND entity_key > ?
                ORDER BY entity_key ASC LIMIT ${DOCS_STAGED_PROMOTION_BATCH_SIZE}`,
              options.runId,
              options.authScope,
              table,
              lastEntityKey,
            );
          if (!rows.length) break;
          stagingProgress.rowsRead += rows.length;
          stagingProgress.batchesRead += 1;
          options.onStagingProgress?.({ ...stagingProgress });
          stagedTelemetry.rowsRead += rows.length;
          stagedTelemetry.batches += 1;
          stagedTelemetry.maxBatchSize = Math.max(
            stagedTelemetry.maxBatchSize,
            rows.length,
          );
          const normalNodeRows: Record<string, unknown>[] = [];
          const normalNodeKeys: string[] = [];
          for (const row of rows) {
            const parsed = decodeDocsSqlJson<Record<string, unknown> | null>(
              row.payload_json,
              null,
            );
            const stagedRow = {
              tableName: row.table_name,
              entityKey: row.entity_key,
              payload: parsed,
              isTombstone: sqliteBoolean(row.is_tombstone),
            };
            const key = stagedRow.entityKey || docsCompositeKey(parsed ?? {});
            const normalNode =
              table === "knowledge_nodes"
              && Boolean(key)
              && parsed != null
              && !stagedRow.isTombstone
              && parsed?.deleted !== true
              && !isProtected(table, key!);
            if (normalNode) {
              normalNodeRows.push(newerReadonlyNodes.has(key!) ? { ...parsed, access: "read", read_only: true } : parsed ?? {});
              normalNodeKeys.push(key!);
            } else {
              await applyOne(stagedRow);
            }
          }
          if (normalNodeRows.length) {
            // Terminal authoritative IDs already established membership before
            // staging rows are applied. Legacy/partial responses still need
            // the row-level membership insertion here.
            if (!authoritativeIds("knowledge_nodes")) {
              await upsertMembershipBatch("knowledge_nodes", normalNodeKeys);
            }
            await upsertDocsNodeBatchAsync(tx, normalNodeRows, now, stagingProgress, options.onStagingProgress);
          }
          stagingProgress.rowsApplied += rows.length;
          options.onStagingProgress?.({ ...stagingProgress });
          const nextKey: string | undefined = rows[rows.length - 1]?.entity_key;
          if (typeof nextKey !== "string" || !nextKey.length || nextKey === lastEntityKey) break;
          lastEntityKey = nextKey;
          if (rows.length < DOCS_STAGED_PROMOTION_BATCH_SIZE) break;
        }
      }
    };

    // Authoritative membership, including IDs without a changed row, was
    // persisted by the batch pass above. Staged rows still handle protected,
    // tombstone and legacy/partial membership transitions individually.
    options.onPromotionPhase?.("staging");
    await applyStagedRows();

    options.onPromotionPhase?.("reconcile");
    const writableScope = writableDocsPromotionScope(options, scopeKey);
    const pendingCreates = writableScope ? await loadDocsPendingNodeCreatesTx(
      tx, options.authScope, scopeKey, writableScope.workspace_id, writableScope.project_id ?? null,
      options.snapshotServerTime,
    ) : new Set<string>();

    const nodeAuthoritative = authoritativeIds("knowledge_nodes");
    const incrementalStaleKeys = (table: string): string[] => {
      const staged = stagedKeysByTable.get(table) ?? new Set<string>();
      const current = scopedMembership.get(table) ?? new Set<string>();
      return [...(staleByTable.get(table) ?? new Set<string>())]
        .filter((key) => current.has(key) && !staged.has(key));
    };
    const fullFallbackStaleKeys = (table: string): string[] =>
      [...(staleByTable.get(table) ?? new Set<string>())]
        .filter((key) => scopedMembership.get(table)?.has(key));
    const nodeStale = incrementalPromotion
      ? incrementalStaleKeys("knowledge_nodes")
      : nodeAuthoritative ? fullFallbackStaleKeys("knowledge_nodes") : [];
    if (nodeStale.length) {
      await forEachDocsPromotionChunk(
        nodeStale,
        async (id) => {
          if (pendingCreates.has(id)) return;
          if (isProtected("knowledge_nodes", id)) {
            await blockMembershipTx("knowledge_nodes", id);
            await setConflict("knowledge_nodes", id, {
              id,
              deleted: true,
              authoritative_scope_id: workspaceId,
            });
            await tx.runAsync(
              "UPDATE knowledge_nodes SET access = 'read', read_only = 1 WHERE id = ?",
              id,
            );
            return;
          }
          await removeMembershipTx("knowledge_nodes", id);
          removeMembership("knowledge_nodes", id);
          if (membershipRefs.has(`knowledge_nodes:${id}`)) return;
          await deleteDocsLiveRowAsync(tx, "knowledge_nodes", id);
        },
        options.assertActive,
      );
    }

    const supertagAuthoritative = authoritativeIds("knowledge_supertags");
    const supertagStale = incrementalPromotion
      ? incrementalStaleKeys("knowledge_supertags")
      : supertagAuthoritative ? fullFallbackStaleKeys("knowledge_supertags") : [];
    if (supertagStale.length) {
      await forEachDocsPromotionChunk(
        supertagStale,
        async (id) => {
          if (isProtected("knowledge_supertags", id)) {
            await blockMembershipTx("knowledge_supertags", id);
            await setConflict("knowledge_supertags", id, {
              id,
              deleted: true,
              authoritative_scope_id: workspaceId,
            });
            return;
          }
          await removeMembershipTx("knowledge_supertags", id);
          removeMembership("knowledge_supertags", id);
          if (membershipRefs.has(`knowledge_supertags:${id}`)) return;
          await deleteDocsLiveRowAsync(tx, "knowledge_supertags", id);
        },
        options.assertActive,
      );
    }

    const fieldAuthoritative = authoritativeIds("knowledge_fields");
    const fieldStale = incrementalPromotion
      ? incrementalStaleKeys("knowledge_fields")
      : fieldAuthoritative ? fullFallbackStaleKeys("knowledge_fields") : [];
    if (fieldStale.length) {
      await forEachDocsPromotionChunk(
        fieldStale,
        async (id) => {
          if (isProtected("knowledge_fields", id)) {
            await blockMembershipTx("knowledge_fields", id);
            await setConflict("knowledge_fields", id, {
              id,
              deleted: true,
              authoritative_scope_id: workspaceId,
            });
            return;
          }
          await removeMembershipTx("knowledge_fields", id);
          removeMembership("knowledge_fields", id);
          if (membershipRefs.has(`knowledge_fields:${id}`)) return;
          await deleteDocsLiveRowAsync(tx, "knowledge_fields", id);
        },
        options.assertActive,
      );
    }

    const isInScope = (table: string, key: string): boolean => {
      const current = scopedMembership.get(table);
      if (incrementalPromotion) return current?.has(key) ?? false;
      return authoritativeIds(table)?.has(key) === true
        || staleByTable.get(table)?.has(key) === true
        || current?.has(key) === true;
    };
    const reconcileRelation = async (
      table: string,
      key: string,
      inScope: boolean,
      authoritative: Set<string> | null,
      remove: () => Promise<void>,
    ): Promise<void> => {
      const shouldRemove = incrementalPromotion
        ? staleByTable.get(table)?.has(key) === true
        : Boolean(authoritative && !authoritative.has(key));
      if (!inScope || !shouldRemove) return;
      if (isProtected(table, key)) {
        await blockMembershipTx(table, key);
        const [first, second] = key.split(":", 2);
        await setConflict(
          table,
          key,
          table === "knowledge_node_supertags"
            ? { node_id: first, supertag_id: second, deleted: true }
            : table === "knowledge_field_values"
              ? { node_id: first, field_id: second, deleted: true }
              : { supertag_id: first, field_id: second, deleted: true },
        );
        return;
      }
      await removeMembershipTx(table, key);
      removeMembership(table, key);
      if (!membershipRefs.has(`${table}:${key}`)) await remove();
    };
    const nodeSupertagAuth = authoritativeIds("knowledge_node_supertags");
    const staleNodeSupertags = incrementalPromotion
      ? incrementalStaleKeys("knowledge_node_supertags")
      : nodeSupertagAuth ? fullFallbackStaleKeys("knowledge_node_supertags") : [];
    await forEachDocsPromotionChunk(
      staleNodeSupertags,
      async (key) => {
        const [nodeId, supertagId] = key.split(":", 2);
        await reconcileRelation(
          "knowledge_node_supertags",
          key,
          isInScope("knowledge_nodes", nodeId) || isInScope("knowledge_supertags", supertagId),
          nodeSupertagAuth,
          () => deleteDocsLiveRowAsync(tx, "knowledge_node_supertags", key),
        );
      },
      options.assertActive,
    );
    const fieldValueAuth = authoritativeIds("knowledge_field_values");
    const staleFieldValues = incrementalPromotion
      ? incrementalStaleKeys("knowledge_field_values")
      : fieldValueAuth ? fullFallbackStaleKeys("knowledge_field_values") : [];
    await forEachDocsPromotionChunk(
      staleFieldValues,
      async (key) => {
        const [nodeId, fieldId] = key.split(":", 2);
        await reconcileRelation(
          "knowledge_field_values",
          key,
          isInScope("knowledge_nodes", nodeId) || isInScope("knowledge_fields", fieldId),
          fieldValueAuth,
          () => deleteDocsLiveRowAsync(tx, "knowledge_field_values", key),
        );
      },
      options.assertActive,
    );
    const supertagFieldAuth = authoritativeIds("knowledge_supertag_fields");
    const staleSupertagFields = incrementalPromotion
      ? incrementalStaleKeys("knowledge_supertag_fields")
      : supertagFieldAuth ? fullFallbackStaleKeys("knowledge_supertag_fields") : [];
    await forEachDocsPromotionChunk(
      staleSupertagFields,
      async (key) => {
        const [supertagId, fieldId] = key.split(":", 2);
        await reconcileRelation(
          "knowledge_supertag_fields",
          key,
          isInScope("knowledge_supertags", supertagId) || isInScope("knowledge_fields", fieldId),
          supertagFieldAuth,
          () => deleteDocsLiveRowAsync(tx, "knowledge_supertag_fields", key),
        );
      },
      options.assertActive,
    );
    const placementAuth = authoritativeIds("knowledge_node_placements");
    const stalePlacements = incrementalPromotion
      ? incrementalStaleKeys("knowledge_node_placements")
      : placementAuth ? fullFallbackStaleKeys("knowledge_node_placements") : [];
    await forEachDocsPromotionChunk(
      stalePlacements,
      async (key) => {
        if (isProtected("knowledge_node_placements", key)) {
          await blockMembershipTx("knowledge_node_placements", key);
          await setConflict("knowledge_node_placements", key, { id: key, deleted: true });
          return;
        }
        await removeMembershipTx("knowledge_node_placements", key);
        removeMembership("knowledge_node_placements", key);
        if (!membershipRefs.has(`knowledge_node_placements:${key}`)) {
          await deleteDocsLiveRowAsync(tx, "knowledge_node_placements", key);
        }
      },
      options.assertActive,
    );
    const edgeAuth = authoritativeIds("knowledge_edges");
    const staleEdges = incrementalPromotion
      ? incrementalStaleKeys("knowledge_edges")
      : edgeAuth ? fullFallbackStaleKeys("knowledge_edges") : [];
    await forEachDocsPromotionChunk(
      staleEdges,
      async (key) => {
        if (isProtected("knowledge_edges", key)) {
          await blockMembershipTx("knowledge_edges", key);
          await setConflict("knowledge_edges", key, { id: key, deleted: true });
          return;
        }
        await removeMembershipTx("knowledge_edges", key);
        removeMembership("knowledge_edges", key);
        if (!membershipRefs.has(`knowledge_edges:${key}`)) {
          await deleteDocsLiveRowAsync(tx, "knowledge_edges", key);
        }
      },
      options.assertActive,
    );

    if (options.scopeSet) {
      const nextKeys = new Set(options.scopeSet.newScopes.map(docsScopeKeyFromEntry));
      for (const previous of options.scopeSet.previousScopes) {
        if (!nextKeys.has(docsScopeKeyFromEntry(previous))) {
          await quarantineDocsScopeAsync(
            tx,
            options.authScope,
            previous,
            "revoke",
            options.finalize?.serverTime ?? now,
          );
        }
      }
      const previousByKey = new Map(
        options.scopeSet.previousScopes.map((scope) => [docsScopeKeyFromEntry(scope), scope]),
      );
      for (const next of options.scopeSet.newScopes) {
        const previous = previousByKey.get(docsScopeKeyFromEntry(next));
        if (previous && !previous.read_only && next.read_only) {
          await quarantineDocsScopeAsync(
            tx,
            options.authScope,
            next,
            "downgrade",
            options.finalize?.serverTime ?? now,
          );
        }
      }
    }

    options.onPromotionPhase?.("finalizing");
    await finalizeDocsSyncRunTx(tx, options);
    return stagedTelemetry;
    }),
    options.assertActive,
    options.onSqliteProgress,
  );
  if (permissionsProjected) advanceDocsPermissionReadEpoch();
  return telemetry;
}

/** Promote a validated Docs run using native async SQLite in production. */
export async function promoteDocsSyncRun(
  options: DocsSyncPromotionOptions,
): Promise<DocsSyncPromotionTelemetry> {
  if (options.staged) {
    return promoteDocsSyncRunCompatibility(options);
  }
  return promoteDocsSyncRunAsync(options);
}

export type DocsScopeMembershipInput = {
  authScope: string;
  scopeKey: string;
  scopeId: string;
  projectId: string | null;
  tableName: string;
  entityKey: string;
  state: string;
  access: string | null;
  readOnly: boolean | null;
  updatedAt: string;
};

/** Insert or refresh one `docs_scope_membership` row inside the caller's transaction. */
export function upsertDocsScopeMembershipInWriter(
  w: SqliteWriter,
  tx: SqliteHandle,
  input: DocsScopeMembershipInput,
): void {
  assertActiveWriter(w);
  tx.insert(schema.docsScopeMembership)
    .values(input)
    .onConflictDoUpdate({
      target: [
        schema.docsScopeMembership.authScope,
        schema.docsScopeMembership.scopeKey,
        schema.docsScopeMembership.tableName,
        schema.docsScopeMembership.entityKey,
      ],
      set: {
        scopeId: input.scopeId,
        projectId: input.projectId,
        state: input.state,
        access: input.access,
        readOnly: input.readOnly,
        updatedAt: input.updatedAt,
      },
    })
    .run();
}

/** Delete one `docs_scope_membership` row inside the caller's transaction. */
export function removeDocsScopeMembershipInWriter(
  w: SqliteWriter,
  tx: SqliteHandle,
  authScope: string,
  scopeKey: string,
  tableName: string,
  entityKey: string,
): void {
  assertActiveWriter(w);
  tx.delete(schema.docsScopeMembership)
    .where(and(
      eq(schema.docsScopeMembership.authScope, authScope),
      eq(schema.docsScopeMembership.scopeKey, scopeKey),
      eq(schema.docsScopeMembership.tableName, tableName),
      eq(schema.docsScopeMembership.entityKey, entityKey),
    ))
    .run();
}

function deleteDocsLiveRowInWriter(
  tx: SqliteHandle,
  table: string,
  key: string,
): void {
  if (table === "knowledge_nodes") {
    tx.delete(schema.knowledgeNodes).where(eq(schema.knowledgeNodes.id, key)).run();
  } else if (table === "knowledge_supertags") {
    tx.delete(schema.knowledgeSupertags).where(eq(schema.knowledgeSupertags.id, key)).run();
  } else if (table === "knowledge_fields") {
    tx.delete(schema.knowledgeFields).where(eq(schema.knowledgeFields.id, key)).run();
  } else if (table === "knowledge_node_supertags") {
    const [nodeId, supertagId] = key.split(":", 2);
    tx.delete(schema.knowledgeNodeSupertags).where(and(
      eq(schema.knowledgeNodeSupertags.nodeId, nodeId),
      eq(schema.knowledgeNodeSupertags.supertagId, supertagId),
    )).run();
  } else if (table === "knowledge_supertag_fields") {
    const [supertagId, fieldId] = key.split(":", 2);
    tx.delete(schema.knowledgeSupertagFields).where(and(
      eq(schema.knowledgeSupertagFields.supertagId, supertagId),
      eq(schema.knowledgeSupertagFields.fieldId, fieldId),
    )).run();
  } else if (table === "knowledge_field_values") {
    const [nodeId, fieldId] = key.split(":", 2);
    tx.delete(schema.knowledgeFieldValues).where(and(
      eq(schema.knowledgeFieldValues.nodeId, nodeId),
      eq(schema.knowledgeFieldValues.fieldId, fieldId),
    )).run();
  } else if (table === "knowledge_node_placements") {
    tx.delete(schema.knowledgeNodePlacements).where(eq(schema.knowledgeNodePlacements.id, key)).run();
  } else if (table === "knowledge_edges") {
    tx.delete(schema.knowledgeEdges).where(eq(schema.knowledgeEdges.id, key)).run();
  }
}

/**
 * Mark a revoked scope's pending Docs operations terminal without deleting
 * the local edit or its conflict payload.  Subsequent syncs must not replay
 * mutations after ACL revocation.
 *
 * Synchronous body for a caller that already owns a coordinator write unit
 * and an open SQLite transaction (`tx`).
 */
export function quarantineRevokedDocsScopeInWriter(
  w: SqliteWriter,
  tx: SqliteHandle,
  authScope: string,
  workspaceId: string,
  projectId?: string | null,
  requestedScopeKey?: string,
  mode: "revoke" | "downgrade" = "revoke",
  assertActive?: () => void,
): void {
  assertActiveWriter(w);
  assertActive?.();
  const scopeKey = requestedScopeKey
    ?? `${workspaceId}|project:${projectId ?? ""}`;
  advanceDocsPermissionReadEpoch();
  const membership = schema.docsScopeMembership;
  const membershipRows = tx
    .select()
    .from(membership)
    .where(eq(membership.authScope, authScope))
    .all();
  const refs = new Map<string, number>();
  const scopedKeys = new Set<string>();
  const otherWritableKeys = new Set<string>();
  for (const row of membershipRows) {
    const compound = `${row.tableName}:${row.entityKey}`;
    if (row.state !== "deleted") refs.set(compound, (refs.get(compound) ?? 0) + 1);
    if (
      row.scopeKey === scopeKey
      && (mode === "revoke" ? row.state !== "deleted" : row.state === "active")
    ) {
      scopedKeys.add(compound);
    }
    if (
      row.scopeKey !== scopeKey
      && row.state === "active"
      && row.readOnly !== true
      && row.access !== "read"
    ) {
      otherWritableKeys.add(compound);
    }
  }
  // Keep the operation identity, not only a table/entity compound key.  Two
  // project scopes may legitimately share the same UUID.  A NULL legacy key
  // is ambiguous and never quarantined on behalf of one scope.
  const scopedOutboxRows = tx
    .select({
      opId: schema.outbox.opId,
      tableName: schema.outbox.tableName,
      entityId: schema.outbox.entityId,
    })
    .from(schema.outbox)
    .where(and(
      eq(schema.outbox.authScope, authScope),
      eq(schema.outbox.docsScopeKey, scopeKey),
    ))
    .all()
    .filter((row) => (DOCS_SCOPE_TABLE_NAMES as readonly string[]).includes(row.tableName));
  const outboxKeys = new Set(
    scopedOutboxRows.map((row) => `${row.tableName}:${row.entityId}`),
  );
  const dirtyKeys = new Set<string>();
  for (const row of tx.select({ id: schema.knowledgeNodes.id })
    .from(schema.knowledgeNodes).where(eq(schema.knowledgeNodes.dirty, true)).all()) {
    dirtyKeys.add(`knowledge_nodes:${row.id}`);
  }
  for (const row of tx.select({ id: schema.knowledgeSupertags.id })
    .from(schema.knowledgeSupertags).where(eq(schema.knowledgeSupertags.dirty, true)).all()) {
    dirtyKeys.add(`knowledge_supertags:${row.id}`);
  }
  for (const row of tx.select({
    nodeId: schema.knowledgeNodeSupertags.nodeId,
    supertagId: schema.knowledgeNodeSupertags.supertagId,
  }).from(schema.knowledgeNodeSupertags)
    .where(eq(schema.knowledgeNodeSupertags.dirty, true)).all()) {
    dirtyKeys.add(`knowledge_node_supertags:${row.nodeId}:${row.supertagId}`);
  }
  for (const row of tx.select({
    nodeId: schema.knowledgeFieldValues.nodeId,
    fieldId: schema.knowledgeFieldValues.fieldId,
  }).from(schema.knowledgeFieldValues)
    .where(eq(schema.knowledgeFieldValues.dirty, true)).all()) {
    dirtyKeys.add(`knowledge_field_values:${row.nodeId}:${row.fieldId}`);
  }
  const now = new Date().toISOString();
  const membershipKey = (table: string, key: string) => and(
    eq(membership.authScope, authScope),
    eq(membership.scopeKey, scopeKey),
    eq(membership.tableName, table),
    eq(membership.entityKey, key),
  );
  const downgradeNode = (key: string): void => {
    tx.update(schema.knowledgeNodes)
      .set({ access: "read", readOnly: true })
      .where(eq(schema.knowledgeNodes.id, key))
      .run();
  };
  for (const compound of scopedKeys) {
    assertActive?.();
    const separator = compound.indexOf(":");
    const table = compound.slice(0, separator);
    const key = compound.slice(separator + 1);
    const protectedRow = dirtyKeys.has(compound) || outboxKeys.has(compound);
    const hasOtherWritableMembership = otherWritableKeys.has(compound);
    if (protectedRow) {
      if (mode === "downgrade" && table === "knowledge_nodes" && !hasOtherWritableMembership) {
        downgradeNode(key);
      }
      tx.update(membership)
        .set({ state: "blocked", updatedAt: now })
        .where(membershipKey(table, key))
        .run();
      continue;
    }
    if (mode === "downgrade") {
      if (table === "knowledge_nodes" && !hasOtherWritableMembership) downgradeNode(key);
      tx.update(membership)
        .set({ state: "readonly", access: "read", readOnly: true, updatedAt: now })
        .where(membershipKey(table, key))
        .run();
      continue;
    }
    removeDocsScopeMembershipInWriter(w, tx, authScope, scopeKey, table, key);
    if ((refs.get(compound) ?? 0) > 1) continue;
    deleteDocsLiveRowInWriter(tx, table, key);
  }
  for (const row of scopedOutboxRows) {
    assertActive?.();
    tx.update(schema.outbox)
      .set({
        retryCount: 5,
        lastError: `quarantine:scope_${mode === "revoke" ? "revoked" : "downgraded"}`,
        blockedReason: mode === "revoke" ? "docs_scope_revoked" : "docs_scope_downgraded",
        docsScopeKey: scopeKey,
      })
      .where(eq(schema.outbox.opId, row.opId))
      .run();
  }
  assertActive?.();
  advanceDocsPermissionReadEpoch();
}

export async function quarantineRevokedDocsScope(
  authScope: string,
  workspaceId: string,
  projectId?: string | null,
  requestedScopeKey?: string,
  mode: "revoke" | "downgrade" = "revoke",
  assertActive?: () => void,
): Promise<void> {
  await runBackgroundSqliteWrite((w) =>
    getDb().transaction((tx) =>
      quarantineRevokedDocsScopeInWriter(
        w,
        tx,
        authScope,
        workspaceId,
        projectId,
        requestedScopeKey,
        mode,
        assertActive,
      ),
    ),
  );
  advanceDocsPermissionReadEpoch();
}

// ---------- docsRepo ----------

export const docsRepo = {
  // ===== 読み取り（ローカルファースト） =====

  /**
   * ローカルキャッシュから指定日の Day ノードを探す（オフライン時の
   * デイリーページ表示フォールバック用。作成はサーバ ensure に委ねる）。
   */
  async findDayNode(date: string): Promise<DocsNode | null> {
    const db = getDb();
    const visibility = await getDocsNodeVisibilityCondition();
    const rowVisibility = await getDocsVisibility("knowledge_nodes");
    const rows = await db
      .select()
      .from(schema.knowledgeNodes)
      .where(
        and(
          eq(schema.knowledgeNodes.nodeType, "day"),
          eq(schema.knowledgeNodes.dayDate, date),
          isNull(schema.knowledgeNodes.archivedAt),
          visibility as never,
        ),
      );
    const row = rows.find((candidate) => docsRowVisible(candidate, rowVisibility));
    return row ? toNode(row) : null;
  },

  /** All visible query candidates, including non-page roots. */
  async listQueryCandidates(): Promise<DocsNode[]> {
    const db = getDb();
    const condition = await getDocsNodeVisibilityCondition();
    const rows = await db.select().from(schema.knowledgeNodes).where(and(
      isNull(schema.knowledgeNodes.archivedAt), condition as never,
      sql`NOT (${schema.knowledgeNodes.title} = '（空行）' AND EXISTS (
        WITH RECURSIVE ancestors(id, parent_id, system_key, workspace_id) AS (
          SELECT initial.id, initial.parent_id, initial.system_key, initial.workspace_id FROM knowledge_nodes initial WHERE initial.id = ${schema.knowledgeNodes.id}
          UNION SELECT parent.id, parent.parent_id, parent.system_key, parent.workspace_id
            FROM knowledge_nodes parent JOIN ancestors child ON parent.id = child.parent_id
            WHERE parent.workspace_id = ${schema.knowledgeNodes.workspaceId}
        ) SELECT 1 FROM ancestors WHERE system_key LIKE 'project_mail:%'
      ))`,
    ));
    const visible = await getDocsVisibility("knowledge_nodes", undefined, new Set(rows.map((row) => row.id)));
    return rows.filter((row) => row.title?.trim() && docsRowVisible(row, visible)).map(toNode);
  },

  /** トップレベルページ一覧（parent_id null / archived_at null / 通常ノードのみ）。 */
  async listPages(options?: {
    diagnostics?: DocsReadDiagnostics;
    signal?: AbortSignal;
    authScope?: string | null;
  }): Promise<DocsNode[]> {
    assertDocsReadActive(options?.signal);
    const db = getDb();
    let authScope: string | null = null;
    let workspaceIds: string[] = [];
    try {
      const hasAuthScopeOverride = options != null && "authScope" in options;
      if (hasAuthScopeOverride) {
        authScope = options.authScope ?? null;
      } else {
        const token = await getToken();
        authScope = token ? getTokenAuthScope(token) : null;
      }
      workspaceIds = await getSavedDocsWorkspaceIds(authScope);
    } catch {
      markDocsReadDegraded(options?.diagnostics, "workspace_projection_unavailable");
    }
    assertDocsReadActive(options?.signal);
    const conditions = [
      isNull(schema.knowledgeNodes.parentId),
      isNull(schema.knowledgeNodes.archivedAt),
      eq(schema.knowledgeNodes.nodeType, "node"),
    ];
    if (workspaceIds.length) {
      // dirty=true の workspace_id null 行は、まだサーバー採番前のローカル作成を
      // 先読み表示するため残す。cleanな旧workspace行は現在のscopeから除外する。
      const workspaceCondition =
        workspaceIds.length === 1
          ? eq(schema.knowledgeNodes.workspaceId, workspaceIds[0])
          : inArray(schema.knowledgeNodes.workspaceId, workspaceIds);
      conditions.push(
        or(workspaceCondition, eq(schema.knowledgeNodes.dirty, true)) as never,
      );
    } else {
      // A fresh/auth-switched account has no trusted workspace projection yet.
      // Never fall back to an unscoped SELECT that would expose another
      // account's clean cache; only unsynced local edits remain visible until
      // the first validated Docs promotion records the current workspace.
      conditions.push(eq(schema.knowledgeNodes.dirty, true) as never);
    }
    // Read root candidates first, projecting no body/content columns. The
    // membership lookup below is then bounded to these IDs instead of
    // materializing the entire Docs membership and outbox tables on JS.
    const rows = await db
      .select({
        id: schema.knowledgeNodes.id,
        workspaceId: schema.knowledgeNodes.workspaceId,
        parentId: schema.knowledgeNodes.parentId,
        rootPageId: schema.knowledgeNodes.rootPageId,
        projectId: schema.knowledgeNodes.projectId,
        source: schema.knowledgeNodes.source,
        access: schema.knowledgeNodes.access,
        readOnly: schema.knowledgeNodes.readOnly,
        systemKey: schema.knowledgeNodes.systemKey,
        title: schema.knowledgeNodes.title,
        description: schema.knowledgeNodes.description,
        nodeType: schema.knowledgeNodes.nodeType,
        sortOrder: schema.knowledgeNodes.sortOrder,
        dirty: schema.knowledgeNodes.dirty,
        createdBy: schema.knowledgeNodes.createdBy,
        updatedBy: schema.knowledgeNodes.updatedBy,
        createdAt: schema.knowledgeNodes.createdAt,
        updatedAt: schema.knowledgeNodes.updatedAt,
        archivedAt: schema.knowledgeNodes.archivedAt,
      })
      .from(schema.knowledgeNodes)
      .where(and(...conditions));
    assertDocsReadActive(options?.signal);
    const rowVisibility = await getDocsVisibility(
      "knowledge_nodes",
      undefined,
      new Set(rows.map((row) => row.id)),
      options?.diagnostics,
      { workspaceIds, authScope },
    );
    assertDocsReadActive(options?.signal);
    return rows
      .filter((row) => docsRowVisible(row, rowVisibility))
      .map(toDocsRootListNode)
      .sort(sortBySortThenTitle);
  },

  /** Read the same visibility-filtered page list with a non-secret diagnostic count. */
  async listPagesWithDiagnostics(options?: {
    signal?: AbortSignal;
    onPages?: (
      pages: DocsNode[],
      readStatus: "success" | "degraded",
      reasons: DocsReadDegradedReason[],
    ) => void;
  }): Promise<DocsPagesReadSummary> {
    const signal = options?.signal;
    assertDocsReadActive(signal);
    let generationStart: DocsReadGeneration;
    try {
      generationStart = await captureDocsReadGeneration();
      assertDocsReadActive(signal);
    } catch (error) {
      if (isDocsReadCancelled(error)) throw error;
      return blockedDocsReadSummary("auth_generation_unknown");
    }
    const readDiagnostics: DocsReadDiagnostics = { reasons: new Set() };
    const token = generationStart.auth.token;
    const pagesFromSqlite = await docsRepo.listPages({
      diagnostics: readDiagnostics,
      signal,
      authScope: token ? getTokenAuthScope(token) : null,
    });
    assertDocsReadActive(signal);
    let generationStatus: DocsReadGenerationStatus;
    try {
      generationStatus = compareDocsReadGeneration(
        generationStart,
        await captureDocsReadGeneration(),
      );
      assertDocsReadActive(signal);
    } catch (error) {
      if (isDocsReadCancelled(error)) throw error;
      return blockedDocsReadSummary("auth_generation_unknown");
    }
    if (generationStatus === "changed" || generationStatus === "unknown") {
      const reason = generationStatus === "changed"
        ? "auth_generation_mismatch"
        : "auth_generation_unknown";
      return {
        ...blockedDocsReadSummary(reason),
        generationStatus,
      };
    }
    const pages = pagesFromSqlite;
    if (generationStatus === "degraded") {
      markDocsReadDegraded(readDiagnostics, "auth_generation_mismatch");
    }
    const fastReadReasons = [...readDiagnostics.reasons];
    options?.onPages?.(
      pages,
      fastReadReasons.length ? "degraded" : "success",
      fastReadReasons,
    );
    // Let React paint the bounded root projection before SecureStore actor
    // checks and non-visible diagnostics run on the same JS/SQLite lane.
    await new Promise<void>((resolve) => setTimeout(resolve, 0));
    assertDocsReadActive(signal);
    const db = getDb();
    let workspaceIds: string[] | null = null;
    let actorScopeStatus: DocsPagesReadSummary["actorScopeStatus"] = "unknown";
    let aggregateStatus: DocsPagesReadSummary["aggregateStatus"] = "success";
    try {
      const token = generationStart.auth.token;
      if (token) {
        actorScopeStatus = "resolved";
        workspaceIds = await getSavedDocsWorkspaceIds(getTokenAuthScope(token));
        assertDocsReadActive(signal);
      }
    } catch (error) {
      if (isDocsReadCancelled(error)) throw error;
      actorScopeStatus = "error";
      aggregateStatus = "error";
      markDocsReadDegraded(readDiagnostics, "workspace_projection_unavailable");
    }

    let activeNodeCount: number | null = null;
    let activeRootCount: number | null = null;
    let localDirtyNodeCount: number | null = null;
    let localDirtyRootCount: number | null = null;
    try {
      const counts = await db
        .select({
          activeNodeCount: count(schema.knowledgeNodes.id),
          activeRootCount: count(sql`CASE WHEN ${schema.knowledgeNodes.parentId} IS NULL THEN 1 END`),
          localDirtyNodeCount: count(sql`CASE WHEN ${schema.knowledgeNodes.dirty} = 1 THEN 1 END`),
          localDirtyRootCount: count(sql`CASE WHEN ${schema.knowledgeNodes.dirty} = 1 AND ${schema.knowledgeNodes.parentId} IS NULL THEN 1 END`),
        })
        .from(schema.knowledgeNodes)
        .where(and(
          eq(schema.knowledgeNodes.nodeType, "node"),
          isNull(schema.knowledgeNodes.archivedAt),
        ));
      assertDocsReadActive(signal);
      activeNodeCount = counts[0]?.activeNodeCount ?? 0;
      activeRootCount = counts[0]?.activeRootCount ?? 0;
      localDirtyNodeCount = counts[0]?.localDirtyNodeCount ?? 0;
      localDirtyRootCount = counts[0]?.localDirtyRootCount ?? 0;
    } catch (error) {
      if (isDocsReadCancelled(error)) throw error;
      aggregateStatus = "error";
      markDocsReadDegraded(readDiagnostics, "diagnostic_aggregate_unavailable");
    }
    let outboxPendingCount: number | null = null;
    let outboxFailedCount: number | null = null;
    if (actorScopeStatus === "resolved") {
      try {
        const token = generationStart.auth.token;
        if (!token) {
          actorScopeStatus = "unknown";
        } else {
          const authScope = getTokenAuthScope(token);
          const counts = await db
            .select({
              total: count(schema.outbox.opId),
              failed: count(sql`CASE WHEN ${schema.outbox.blockedReason} IS NOT NULL OR ${schema.outbox.retryCount} >= 5 OR COALESCE(${schema.outbox.lastError}, '') LIKE 'conflict:%' THEN 1 END`),
            })
            .from(schema.outbox)
            .where(and(
              eq(schema.outbox.authScope, authScope),
              like(schema.outbox.tableName, "knowledge_%"),
            ));
          assertDocsReadActive(signal);
          outboxPendingCount = Math.max(0, (counts[0]?.total ?? 0) - (counts[0]?.failed ?? 0));
          outboxFailedCount = counts[0]?.failed ?? 0;
        }
      } catch (error) {
        if (isDocsReadCancelled(error)) throw error;
        actorScopeStatus = "error";
        aggregateStatus = "error";
        markDocsReadDegraded(readDiagnostics, "actor_scope_unavailable");
      }
    }
    const readDegradedReasons = [...readDiagnostics.reasons];
    return {
      source: "local-cache",
      pages,
      visibleCount: pages.length,
      activeNodeCount,
      activeRootCount,
      localDirtyNodeCount,
      localDirtyRootCount,
      workspaceProjectionCount: workspaceIds?.length ?? null,
      outboxPendingCount,
      outboxFailedCount,
      actorScopeStatus,
      aggregateStatus,
      readStatus: readDegradedReasons.length || aggregateStatus === "error" || actorScopeStatus === "error"
        ? "degraded"
        : "success",
      readDegradedReasons,
      generationStatus,
    };
  },

  /** 子ノード一覧（sort_order 昇順、archived を除外）。 */
  async listChildren(parentId: string): Promise<DocsNode[]> {
    const db = getDb();
    const visibility = await getDocsNodeVisibilityCondition();
    const rows = await db
      .select()
      .from(schema.knowledgeNodes)
      .where(
        and(
          eq(schema.knowledgeNodes.parentId, parentId),
          isNull(schema.knowledgeNodes.archivedAt),
          visibility as never,
        ),
      )
      .orderBy(asc(schema.knowledgeNodes.sortOrder));
    // Enter uses this read to place the next sibling. Resolve membership only
    // for the sibling candidates, not every node in a large personal scope.
    // The shared projection retains scope witnesses and pending-edit guards.
    const rowVisibility = await getDocsVisibility(
      "knowledge_nodes",
      await getDocsNodeScopeKeys(parentId),
      new Set(rows.map((row) => row.id)),
    );
    return rows
      .filter((row) => docsRowVisible(row, rowVisibility))
      .map(toNode)
      .sort(sortBySortThenTitle);
  },

  /** ルート配下のアウトラインを1クエリで取得する。 */
  async listOutline(rootNodeId: string, includeArchived = false): Promise<DocsNode[]> {
    const db = getDb();
    const root = await getNodeRow(rootNodeId);
    const pageRootId = root?.rootPageId ?? root?.id ?? rootNodeId;
    const visibility = await getDocsNodeVisibilityCondition();
    const rows = await db
      .select()
      .from(schema.knowledgeNodes)
      .where(
        and(
          or(
            eq(schema.knowledgeNodes.rootPageId, pageRootId),
            eq(schema.knowledgeNodes.parentId, rootNodeId),
          ),
          visibility as never,
        ),
      );
    const rowVisibility = await getDocsVisibility(
      "knowledge_nodes",
      await getDocsNodeScopeKeys(rootNodeId, root),
      new Set(rows.map((row) => row.id)),
    );
    return rows
      .filter((row) => docsRowVisible(row, rowVisibility))
      .map(toNode)
      .filter((node) => node.id !== rootNodeId)
      .filter((node) => includeArchived || !node.archived_at);
  },

  /** Read reference placements without changing the canonical node's parent. */
  async listOutlineReferences(rootNodeId: string, parentIds: string[]): Promise<Array<{
    id: string; parentId: string; sortOrder: number | null; node: DocsNode;
  }>> {
    const auth = await getTokenSnapshot();
    if (!auth.token) return [];
    const root = await getNodeRow(rootNodeId);
    if (!root || !parentIds.length) return [];
    const scopeKeys = await getDocsNodeScopeKeys(rootNodeId, root);
    const rootVisibility = await getDocsVisibility("knowledge_nodes", scopeKeys, new Set([rootNodeId]));
    if (!docsRowVisible(root, rootVisibility)) return [];
    const db = getDb();
    const parentRows = await db.select().from(schema.knowledgeNodes).where(and(
      sql`${schema.knowledgeNodes.id} IN (SELECT value FROM json_each(${JSON.stringify(parentIds)}))`,
      or(eq(schema.knowledgeNodes.id, rootNodeId), eq(schema.knowledgeNodes.rootPageId, root.rootPageId ?? root.id)),
    ));
    const parentVisibility = await getDocsVisibility("knowledge_nodes", scopeKeys, new Set(parentIds));
    const visibleParentIds = parentRows.filter((row) => !row.archivedAt && row.workspaceId === root.workspaceId
      && row.projectId === root.projectId && docsRowVisible(row, parentVisibility)).map((row) => row.id);
    if (!visibleParentIds.length) return [];
    const placements = await db.select().from(schema.knowledgeNodePlacements).where(
      sql`${schema.knowledgeNodePlacements.parentNodeId} IN (SELECT value FROM json_each(${JSON.stringify(visibleParentIds)}))`,
    );
    if (!placements.length) return [];
    const placementVisibility = await getDocsVisibility("knowledge_node_placements", scopeKeys, new Set(placements.map((p) => p.id)));
    // Relation rows have no workspace column; without membership they cannot
    // safely be attributed to the current actor.
    if (!placementVisibility.membershipAvailable) return [];
    const candidates = placements.filter((p) => docsRelationVisible(p.id, placementVisibility));
    if (!candidates.length) return [];
    const nodeIds = [...new Set(candidates.map((p) => p.nodeId))];
    const visibility = await getDocsNodeVisibilityCondition();
    const targetRows = await db.select().from(schema.knowledgeNodes).where(and(
      sql`${schema.knowledgeNodes.id} IN (SELECT value FROM json_each(${JSON.stringify(nodeIds)}))`,
      visibility as never,
    ));
    const nodeVisibility = await getDocsVisibility("knowledge_nodes", scopeKeys, new Set(nodeIds));
    const targets = new Map(targetRows.filter((row) => !row.archivedAt
      && row.workspaceId === root.workspaceId && row.projectId === root.projectId
      && docsRowVisible(row, nodeVisibility)).map((row) => [row.id, toNode(row)]));
    const currentAuth = await getTokenSnapshot();
    if (currentAuth.token !== auth.token || currentAuth.revision !== auth.revision) return [];
    return candidates.flatMap((placement) => {
      const node = targets.get(placement.nodeId);
      return node ? [{ id: placement.id, parentId: placement.parentNodeId, sortOrder: placement.sortOrder ?? null, node }] : [];
    });
  },

  async getNode(id: string): Promise<DocsNode | null> {
    const row = await getNodeRow(id);
    if (!row) return null;
    // getNodeRow is also used by local mutation guards and intentionally
    // remains a raw lookup.  Public reads must apply the current account
    // projection before exposing a cached clean row.
    const rowVisibility = await getDocsVisibility(
      "knowledge_nodes",
      await getDocsNodeScopeKeys(id, row),
      new Set([id]),
    );
    if (!docsRowVisible(row, rowVisibility)) return null;
    return toNode(row);
  },

  /** system_key からノードを引く（クリップ取り込み先のローカル解決に使う）。 */
  async getNodeBySystemKey(systemKey: string): Promise<DocsNode | null> {
    const key = systemKey.trim();
    if (!key) return null;
    const db = getDb();
    const visibility = await getDocsNodeVisibilityCondition();
    const rowVisibility = await getDocsVisibility("knowledge_nodes");
    const rows = await db
      .select()
      .from(schema.knowledgeNodes)
      .where(
        and(
          eq(schema.knowledgeNodes.systemKey, key),
          isNull(schema.knowledgeNodes.archivedAt),
          visibility as never,
        ),
      );
    const row = rows.find((candidate) => docsRowVisible(candidate, rowVisibility));
    return row ? toNode(row) : null;
  },

  /** ノードに付与されたスーパータグ一覧。 */
  async getNodeTags(nodeId: string): Promise<DocsSupertag[]> {
    const nodeRow = await getNodeRow(nodeId);
    if (!nodeRow) return [];
    const nodeScopeKeys = await getDocsNodeScopeKeys(nodeId, nodeRow);
    const nodeVisibility = await getDocsVisibility("knowledge_nodes", nodeScopeKeys, new Set([nodeId]));
    if (!docsRowVisible(nodeRow, nodeVisibility)) return [];
    const db = getDb();
    const visibility = await getDocsVisibility("knowledge_supertags", nodeScopeKeys);
    const relationVisibility = await getDocsVisibility("knowledge_node_supertags", nodeScopeKeys);
    const rows = await db
      .select({
        supertag: schema.knowledgeSupertags,
        nodeId: schema.knowledgeNodeSupertags.nodeId,
        supertagId: schema.knowledgeNodeSupertags.supertagId,
      })
      .from(schema.knowledgeNodeSupertags)
      .innerJoin(
        schema.knowledgeSupertags,
        eq(
          schema.knowledgeNodeSupertags.supertagId,
          schema.knowledgeSupertags.id,
        ),
      )
      .where(eq(schema.knowledgeNodeSupertags.nodeId, nodeId));
    return rows
      .filter((row) =>
        docsRelationVisible(`${row.nodeId}:${row.supertagId}`, relationVisibility),
      )
      .filter((row) => docsRowVisible(row.supertag, visibility))
      .map((r) => toSupertag(r.supertag));
  },

  /** ノードのタグに紐づくフィールド定義と現在値のペア一覧。 */
  async getNodeFieldValues(
    nodeId: string,
  ): Promise<Array<{ field: DocsField; value: DocsFieldValue | null }>> {
    const nodeRow = await getNodeRow(nodeId);
    if (!nodeRow) return [];
    const nodeScopeKeys = await getDocsNodeScopeKeys(nodeId, nodeRow);
    const nodeVisibility = await getDocsVisibility("knowledge_nodes", nodeScopeKeys);
    if (!docsRowVisible(nodeRow, nodeVisibility)) return [];
    const db = getDb();
    const visibility = await getDocsVisibility("knowledge_fields", nodeScopeKeys);
    const nodeSupertagVisibility = await getDocsVisibility("knowledge_node_supertags", nodeScopeKeys);
    const supertagFieldVisibility = await getDocsVisibility("knowledge_supertag_fields", nodeScopeKeys);
    const fieldValueVisibility = await getDocsVisibility("knowledge_field_values", nodeScopeKeys);
    const tagRows = await db
      .select({ supertagId: schema.knowledgeNodeSupertags.supertagId })
      .from(schema.knowledgeNodeSupertags)
      .where(eq(schema.knowledgeNodeSupertags.nodeId, nodeId));
    const supertagIds = tagRows
      .filter((row) =>
        docsRelationVisible(`${nodeId}:${row.supertagId}`, nodeSupertagVisibility),
      )
      .map((r) => r.supertagId);
    if (!supertagIds.length) return [];

    const stFieldRows = await db
      .select()
      .from(schema.knowledgeSupertagFields)
      .where(inArray(schema.knowledgeSupertagFields.supertagId, supertagIds));
    const visibleStFieldRows = stFieldRows.filter((row) =>
      docsRelationVisible(`${row.supertagId}:${row.fieldId}`, supertagFieldVisibility),
    );
    const fieldIds = Array.from(
      new Set(visibleStFieldRows.map((r) => r.fieldId)),
    );
    if (!fieldIds.length) return [];

    const fieldRows = await db
      .select()
      .from(schema.knowledgeFields)
      .where(inArray(schema.knowledgeFields.id, fieldIds));
    const valueRows = await db
      .select()
      .from(schema.knowledgeFieldValues)
      .where(eq(schema.knowledgeFieldValues.nodeId, nodeId));

    const valueByField = new Map<string, DbFieldValue>();
    for (const v of valueRows) {
      if (
        docsRelationVisible(`${nodeId}:${v.fieldId}`, fieldValueVisibility)
      ) valueByField.set(v.fieldId, v);
    }
    const sortByField = new Map<string, number>();
    for (const sf of visibleStFieldRows) {
      if (typeof sf.sortOrder === "number") {
        sortByField.set(sf.fieldId, sf.sortOrder);
      }
    }

    return fieldRows
      .filter((row) => docsRowVisible(row, visibility))
      .map((row) => {
        const value = valueByField.get(row.id);
        return {
          field: toField(row),
          value: value ? toFieldValue(value) : null,
        };
      })
      .sort((a, b) => {
        const aSort = sortByField.get(a.field.id) ?? a.field.sort_order ?? 0;
        const bSort = sortByField.get(b.field.id) ?? b.field.sort_order ?? 0;
        return aSort - bSort;
      });
  },

  /** 検索用: タグに紐付かない値も含め、同一ライブラリの可視フィールドと値を返す。 */
  async getQueryNodeFieldValues(nodeId: string): Promise<Array<{ field: DocsField; value: DocsFieldValue | null }>> {
    const nodeRow = await getNodeRow(nodeId);
    if (!nodeRow) return [];
    const scopeKeys = await getDocsNodeScopeKeys(nodeId, nodeRow);
    const [nodeVisibility, fieldVisibility, valueVisibility] = await Promise.all([
      getDocsVisibility("knowledge_nodes", scopeKeys, new Set([nodeId])),
      getDocsVisibility("knowledge_fields", scopeKeys),
      getDocsVisibility("knowledge_field_values", scopeKeys),
    ]);
    if (!docsRowVisible(nodeRow, nodeVisibility)) return [];
    const db = getDb();
    const [fields, values] = await Promise.all([
      db.select().from(schema.knowledgeFields),
      db.select().from(schema.knowledgeFieldValues).where(eq(schema.knowledgeFieldValues.nodeId, nodeId)),
    ]);
    const valuesById = new Map(values.filter((row) => docsRelationVisible(`${nodeId}:${row.fieldId}`, valueVisibility)).map((row) => [row.fieldId, row]));
    return fields.filter((field) => field.workspaceId === nodeRow.workspaceId && docsRowVisible(field, fieldVisibility)).map((field) => {
      const value = valuesById.get(field.id);
      return { field: toField(field), value: value ? toFieldValue(value) : null };
    });
  },

  /** ローカルに存在するスーパータグ全件（name 昇順）。タグ選択 UI 用。 */
  async listSupertags(): Promise<DocsSupertag[]> {
    const db = getDb();
    const visibility = await getDocsVisibility("knowledge_supertags");
    const rows = await db.select().from(schema.knowledgeSupertags);
    return rows
      .filter((row) => docsRowVisible(row, visibility))
      .map(toSupertag)
      .sort((a, b) =>
        String(a.name ?? "").localeCompare(String(b.name ?? "")),
      );
  },

  /** 指定タグと親タグのフィールド定義をローカルで解決する。 */
  async getClipSupertagFields(tagIds: string[]): Promise<Record<string, DocsField[]>> {
    const db = getDb();
    const tags = await this.listSupertags();
    const byId = new Map(tags.map((tag) => [tag.id, tag]));
    const links = await db.select().from(schema.knowledgeSupertagFields);
    const fields = await db.select().from(schema.knowledgeFields);
    const visible = await getDocsVisibility("knowledge_fields");
    const linkVisibility = await getDocsVisibility("knowledge_supertag_fields");
    const fieldMap = new Map(fields.filter((field) => docsRowVisible(field, visible)).map((field) => [field.id, toField(field)]));
    const result: Record<string, DocsField[]> = {};
    for (const tagId of tagIds) {
      const ids = new Set<string>();
      let id: string | null | undefined = tagId;
      const visited = new Set<string>();
      while (id && !visited.has(id)) {
        visited.add(id);
        const tag = byId.get(id);
        for (const link of links) {
          const field = fieldMap.get(link.fieldId);
          if (link.supertagId === id && tag && field && field.workspace_id === tag.workspace_id
            && docsRelationVisible(`${link.supertagId}:${link.fieldId}`, linkVisibility)) ids.add(link.fieldId);
        }
        id = byId.get(id)?.parent_supertag_id;
      }
      result[tagId] = Array.from(ids).map((fieldId) => fieldMap.get(fieldId)).filter((field): field is DocsField => Boolean(field));
    }
    return result;
  },

  /** バックリンク（target=nodeId のエッジ元ノード）。 */
  async getBacklinks(nodeId: string): Promise<DocsNode[]> {
    const nodeRow = await getNodeRow(nodeId);
    if (!nodeRow) return [];
    const nodeScopeKeys = await getDocsNodeScopeKeys(nodeId, nodeRow);
    const nodeVisibility = await getDocsVisibility("knowledge_nodes", nodeScopeKeys, new Set([nodeId]));
    if (!docsRowVisible(nodeRow, nodeVisibility)) return [];
    const db = getDb();
    const visibility = await getDocsNodeVisibilityCondition();
    const edgeVisibility = await getDocsVisibility("knowledge_edges", nodeScopeKeys);
    const rows = await db
      .select({
        node: schema.knowledgeNodes,
        edgeId: schema.knowledgeEdges.id,
      })
      .from(schema.knowledgeEdges)
      .innerJoin(
        schema.knowledgeNodes,
        eq(schema.knowledgeEdges.sourceNodeId, schema.knowledgeNodes.id),
      )
      .where(and(eq(schema.knowledgeEdges.targetNodeId, nodeId), visibility as never));
    const rowVisibility = await getDocsVisibility(
      "knowledge_nodes", nodeScopeKeys, new Set(rows.map((row) => row.node.id)),
    );
    return rows
      .filter((row) =>
        docsRelationVisible(row.edgeId, edgeVisibility),
      )
      .filter((row) => docsRowVisible(row.node, rowVisibility))
      .map((r) => toNode(r.node));
  },

  /** 参照先（source=nodeId のエッジ target ノード）。 */
  async getOutgoingReferences(nodeId: string): Promise<DocsNode[]> {
    const nodeRow = await getNodeRow(nodeId);
    if (!nodeRow) return [];
    const nodeScopeKeys = await getDocsNodeScopeKeys(nodeId, nodeRow);
    const nodeVisibility = await getDocsVisibility("knowledge_nodes", nodeScopeKeys, new Set([nodeId]));
    if (!docsRowVisible(nodeRow, nodeVisibility)) return [];
    const db = getDb();
    const visibility = await getDocsNodeVisibilityCondition();
    const edgeVisibility = await getDocsVisibility("knowledge_edges", nodeScopeKeys);
    const rows = await db
      .select({
        node: schema.knowledgeNodes,
        edgeId: schema.knowledgeEdges.id,
      })
      .from(schema.knowledgeEdges)
      .innerJoin(
        schema.knowledgeNodes,
        eq(schema.knowledgeEdges.targetNodeId, schema.knowledgeNodes.id),
      )
      .where(and(eq(schema.knowledgeEdges.sourceNodeId, nodeId), visibility as never));
    const rowVisibility = await getDocsVisibility(
      "knowledge_nodes", nodeScopeKeys, new Set(rows.map((row) => row.node.id)),
    );
    return rows
      .filter((row) => docsRelationVisible(row.edgeId, edgeVisibility))
      .filter((row) => docsRowVisible(row.node, rowVisibility))
      .map((row) => toNode(row.node));
  },

  /** オフライン検索（title / description の部分一致）。 */
  async searchLocal(q: string): Promise<DocsNode[]> {
    const term = q.trim();
    if (!term) return [];
    const db = getDb();
    const pattern = `%${term}%`;
    const visibility = await getDocsNodeVisibilityCondition();
    const rowVisibility = await getDocsVisibility("knowledge_nodes");
    const rows = await db
      .select()
      .from(schema.knowledgeNodes)
      .where(
        and(
          isNull(schema.knowledgeNodes.archivedAt),
          or(
            like(schema.knowledgeNodes.title, pattern),
            like(schema.knowledgeNodes.description, pattern),
          ),
          visibility as never,
        ),
      );
    return rows
      .filter((row) => docsRowVisible(row, rowVisibility))
      .map(toNode)
      .sort(sortBySortThenTitle);
  },

  // ===== 書き込み（ローカル反映 + outbox） =====

  createClipIngestTree,
  findClipIngestDuplicate,
  getClipIngestSnapshot,

  async createNode(input: {
    parentId?: string | null;
    workspaceId?: string;
    projectId?: string | null;
    title: string;
    description?: string;
    nodeType?: string;
    dayDate?: string | null;
    sortOrder?: number;
    bodyJson?: Record<string, unknown>;
    bodyText?: string | null;
    sourceRefs?: readonly unknown[];
  }, options?: DocsCreateOptions): Promise<DocsNode> {
    const expected = options?.guard?.auth ?? await getTokenSnapshot();
    if (!expected.token) throw new Error("ログインしてからDocsを作成してください");
    const authScope = getTokenAuthScope(expected.token);
    const result = await runForegroundSqliteWrite(async () => {
      const current = await getTokenSnapshot();
      if (current.token !== expected.token || current.revision !== expected.revision) {
        throw new Error("認証が変わりました。Docsを開き直してから再度お試しください");
      }
      const db = getDb();
      const id = options?.id ?? randomId();
      const now = new Date().toISOString();
      const rawTitle = input.title ?? "";
      const title = rawTitle.trim().length === 0 ? "" : rawTitle;
      const anchor = options?.afterId ? await getNodeRowAsync(options.afterId) : null;
      if (options?.afterId && !anchor) throw new Error("基準ノードが見つかりません");
      if (anchor) resolveDocsParentCreateScope(db, authScope, anchor);
      if (anchor && options?.expectedParentId !== undefined && anchor.parentId !== options.expectedParentId) {
        throw new Error("基準行の階層が変わりました。入力内容を保持しているため確認してから再試行してください");
      }
      if (options?.guard && anchor && (anchor.workspaceId !== options.guard.workspaceId
        || (anchor.projectId ?? null) !== options.guard.projectId)) {
        throw new Error("Docsの保存先が変わりました。開き直してから再度お試しください");
      }
      let parentId = anchor?.parentId ?? input.parentId ?? null;
      let parent = parentId ? await getNodeRowAsync(parentId) : null;
      if (parentId) assertDocsWritable(parent);
      const projectId = anchor ? anchor.projectId ?? null
        : input.projectId !== undefined ? input.projectId ?? null : parent?.projectId ?? null;
      const scope = parent
        ? resolveDocsParentCreateScope(db, authScope, parent)
        : resolveDocsCreateScope(db, authScope, projectId, anchor?.workspaceId ?? input.workspaceId);
      if (options?.guard && (scope.workspaceId !== options.guard.workspaceId
        || projectId !== options.guard.projectId)) {
        throw new Error("Docsの保存先が変わりました。開き直してから再度お試しください");
      }
      const existing = options?.id ? await getNodeRowAsync(id) : null;
      if (existing) {
        resolveDocsParentCreateScope(db, authScope, existing);
        const receipt = db.select().from(schema.outbox).where(and(
          eq(schema.outbox.authScope, authScope), eq(schema.outbox.docsScopeKey, scope.scopeKey),
          eq(schema.outbox.tableName, "knowledge_nodes"), eq(schema.outbox.entityId, id),
          eq(schema.outbox.action, "create"),
        )).get();
        if (existing.parentId !== parentId || existing.workspaceId !== scope.workspaceId
          || (existing.projectId ?? null) !== projectId || existing.systemKey
          || (!receipt && existing.createdBy !== authScope.slice("auth:".length))) {
          throw new Error("作成する行の識別子が既存のDocsと一致しません");
        }
        // A retry after commit must retain subsequent typing and the original outbox.
        return toNode(existing);
      }
      if (input.workspaceId !== undefined && input.workspaceId !== scope.workspaceId) {
        throw new Error("親nodeと作成対象workspaceが一致しません");
      }
      // Project documents belong beneath their canonical information root.
      if (!parentId && projectId) {
        const roots = db.select().from(schema.knowledgeNodes).where(and(
          eq(schema.knowledgeNodes.workspaceId, scope.workspaceId),
          eq(schema.knowledgeNodes.projectId, projectId),
          eq(schema.knowledgeNodes.systemKey, `project_information:${projectId}`),
          isNull(schema.knowledgeNodes.archivedAt),
        )).all();
        if (roots.length !== 1) throw new Error("ProjectのDocs保存先を同期してから再度お試しください");
        parent = roots[0];
        parentId = parent.id;
        resolveDocsParentCreateScope(db, authScope, parent);
      }
      if (
        parent
        && input.projectId !== undefined
        && (input.projectId ?? null) !== (parent.projectId ?? null)
      ) {
        throw new Error("親nodeと作成対象Projectが一致しません");
      }
      if (parentId) assertDocsWritable(parent);
      if (parent?.archivedAt) throw new Error("アーカイブ済みnodeの下には作成できません");
      if (parent?.systemKey?.trim() === "project_information_root" && projectId == null) {
        throw new Error("案件情報hub直下にはProject経由でのみ作成できます");
      }
      let sortOrder =
        typeof input.sortOrder === "number"
          ? input.sortOrder
          : anchor ? 0 : await nextSortOrder(parentId);
      let rebalanced: DbNode[] = [];
      if (anchor) {
        // All SQLite reads stay behind the writer coordinator. Read one successor,
        // without decoding every sibling/body or enumerating the entire outbox.
        const siblingCondition = and(
          parentId ? eq(schema.knowledgeNodes.parentId, parentId) : isNull(schema.knowledgeNodes.parentId),
          eq(schema.knowledgeNodes.workspaceId, scope.workspaceId),
          projectId ? eq(schema.knowledgeNodes.projectId, projectId) : isNull(schema.knowledgeNodes.projectId),
          isNull(schema.knowledgeNodes.archivedAt),
          sql`(exists (select 1 from docs_scope_membership m where m.auth_scope = ${authScope}
            and m.scope_key = ${scope.scopeKey} and m.table_name = 'knowledge_nodes'
            and m.entity_key = ${schema.knowledgeNodes.id} and m.state in ('active', 'readonly'))
            or (${schema.knowledgeNodes.dirty} = 1 and exists (select 1 from outbox o
              where o.auth_scope = ${authScope} and o.docs_scope_key = ${scope.scopeKey}
              and o.table_name = 'knowledge_nodes' and o.entity_id = ${schema.knowledgeNodes.id}
              and o.blocked_reason is null)))`,
        );
        const currentOrder = anchor.sortOrder ?? 0;
        const next = db.select({ id: schema.knowledgeNodes.id, sortOrder: schema.knowledgeNodes.sortOrder }).from(schema.knowledgeNodes)
          .where(and(siblingCondition, sql`${schema.knowledgeNodes.id} <> ${anchor.id}`,
            sql`${schema.knowledgeNodes.sortOrder} >= ${currentOrder}`))
          .orderBy(asc(schema.knowledgeNodes.sortOrder)).limit(1).get();
        sortOrder = next ? currentOrder + ((next.sortOrder ?? currentOrder) - currentOrder) / 2 : currentOrder + 1;
        if (anchor.sortOrder == null || !Number.isFinite(sortOrder) || sortOrder <= currentOrder
          || (next && sortOrder >= (next.sortOrder ?? currentOrder))) {
          rebalanced = db.select().from(schema.knowledgeNodes).where(siblingCondition).all()
            .sort((a, b) => compareDocsOutlineOrder(toNode(a), toNode(b)));
          const index = rebalanced.findIndex((row) => row.id === anchor.id);
          if (index < 0) throw new Error("基準ノードの権限を確認できません");
          for (const row of rebalanced) {
            resolveDocsParentCreateScope(db, authScope, row);
            if (row.systemKey?.trim() === "project_information_root"
              || (row.systemKey?.trim() ?? "").startsWith("project_information:")) {
              throw new Error("案件情報の正本行は通常のDocs操作で再配置できません");
            }
          }
          sortOrder = (index + 1) * 1024 + (index + 1 < rebalanced.length ? 512 : 1024);
        }
      }
      // root_page_id はサーバ権威。ローカルは親から推定し、pull で正規化される。
      let rootPageId: string | null = null;
      if (parentId) {
        rootPageId = parent?.rootPageId ?? parent?.id ?? null;
      }
      const nodeType = input.nodeType ?? "node";
      // Empty outline rows are first-class content, but they must carry the
      // same discriminator that the server validates.  Normalize every local
      // ``title: ""`` create before applying it to SQLite or enqueueing it so
      // Enter/createSibling cannot produce a legacy naked empty node.
      const explicitBlank = nodeType === "node" && title === "";
      const bodyJson = explicitBlank
        ? blankParagraphBodyJson(input.bodyJson)
        : input.bodyJson ?? null;
      // `body_text` is a title-derived search mirror.  The server writer
      // computes the same value even when an older caller omits bodyText;
      // keep the optimistic row and its create payload convergent while
      // preserving the explicit blank representation.
      const bodyText = explicitBlank ? "" : title;
      const sourceRefs = sanitizeClipIngestSourceRefs(input.sourceRefs);
      const node: DocsNode = {
        id,
        workspace_id: scope.workspaceId,
        parent_id: parentId,
        root_page_id: rootPageId,
        project_id: projectId,
        source: scope.source as DocsNode["source"],
        access: scope.access as DocsNode["access"],
        read_only: false,
        system_key: null,
        title,
        aliases: [],
        description: input.description ?? null,
        body_json: bodyJson,
        body_text: bodyText,
        node_type: nodeType as DocsNode["node_type"],
        is_explicit_blank: explicitBlank,
        display_props: null,
        query_json: null,
        view_json: null,
        day_date: input.dayDate ?? null,
        sort_order: sortOrder,
        created_by: null,
        updated_by: null,
        created_at: now,
        updated_at: now,
        archived_at: null,
      };
      const committed = await getTokenSnapshot();
      if (committed.token !== expected.token || committed.revision !== expected.revision) {
        throw new Error("認証が変わりました。Docsを開き直してから再度お試しください");
      }
      // The node, projection and sendable operation are one atomic local write.
      // A failed enqueue cannot leave an orphaned unsendable note.
      db.transaction((tx) => {
        if (anchor) resolveDocsParentCreateScope(tx, authScope, anchor);
        if (parent) resolveDocsParentCreateScope(tx, authScope, parent);
        else resolveDocsCreateScope(tx, authScope, projectId, scope.workspaceId);
        for (const [index, row] of rebalanced.entries()) {
          resolveDocsParentCreateScope(tx, authScope, row);
          const order = (index + 1) * 1024;
          const operations = tx.select().from(schema.outbox).where(and(
            eq(schema.outbox.authScope, authScope), eq(schema.outbox.docsScopeKey, scope.scopeKey),
            eq(schema.outbox.tableName, "knowledge_nodes"), eq(schema.outbox.entityId, row.id),
          )).orderBy(asc(schema.outbox.createdAt)).all();
          if (operations.some((op) => op.blockedReason || op.conflictPayload || op.retryCount >= 5
            || op.action === "delete"
            || (op.lastError ?? "").startsWith("conflict:"))) {
            throw new Error("順序を変更する行に未解決の同期競合があります。入力内容は保持しています。");
          }
          const mergeable = operations[operations.length - 1];
          tx.update(schema.knowledgeNodes).set({ sortOrder: order, updatedAt: now, dirty: true })
            .where(eq(schema.knowledgeNodes.id, row.id)).run();
          if (mergeable && ["create", "update"].includes(mergeable.action)) {
            tx.update(schema.outbox).set({ payload: JSON.stringify({ ...JSON.parse(mergeable.payload), sort_order: order }) })
              .where(eq(schema.outbox.opId, mergeable.opId)).run();
          } else {
            tx.insert(schema.outbox).values({
              opId: randomId(), createdAt: Date.now(), tableName: "knowledge_nodes", action: "update",
              entityId: row.id, authScope, docsScopeKey: scope.scopeKey,
              payload: JSON.stringify({ sort_order: order }), baseUpdatedAt: row.serverUpdatedAt ?? null,
              basePayload: toNode(row), retryCount: 0, lastError: null, conflictPayload: null, blockedReason: null,
            }).run();
          }
        }
        tx.insert(schema.knowledgeNodes).values({
          ...remoteDocsNodeValues(node, now), dirty: true, serverUpdatedAt: null,
        }).run();
        tx.insert(schema.docsScopeMembership).values({
          authScope, scopeKey: scope.scopeKey, scopeId: scope.workspaceId,
          projectId, tableName: "knowledge_nodes", entityKey: id,
          state: "active", access: scope.access, readOnly: false, updatedAt: now,
        }).run();
        tx.insert(schema.outbox).values({
          opId: randomId(), createdAt: Date.now(), tableName: "knowledge_nodes",
          action: "create", entityId: id, authScope, docsScopeKey: scope.scopeKey,
          baseUpdatedAt: null, basePayload: null, conflictPayload: null,
          retryCount: 0, lastError: null, blockedReason: null,
          payload: JSON.stringify({
            id,
            workspace_id: node.workspace_id,
            parent_id: parentId,
            project_id: projectId,
            title: node.title,
            ...(node.body_text !== null ? { body_text: node.body_text } : {}),
            description: node.description,
            node_type: nodeType,
            day_date: node.day_date,
            sort_order: sortOrder,
            ...(node.body_json !== null ? { body_json: node.body_json } : {}),
            ...(sourceRefs.length ? { source_refs: sourceRefs } : {}),
          }),
        }).run();
      });
      return node;
    });
    notifyMutationQueued(authScope);
    return result;
  },

  /** 現在行と同じ階層の直後へノードを作成する。 */
  async createSiblingAfter(id: string, title = "", options?: Omit<DocsCreateOptions, "afterId">): Promise<DocsNode> {
    return this.createNode({ title }, { ...options, afterId: id });
  },

  async updateNode(
    id: string,
    patch: {
      title?: string;
      description?: string;
      bodyJson?: object;
      bodyText?: string | null;
      sourceRefs?: readonly unknown[];
      sortOrder?: number;
      projectId?: string | null;
    },
    guard?: DocsMutationGuard,
  ): Promise<DocsNode> {
    const db = getDb();
    const authAtRead = guard ? await getTokenSnapshot() : null;
    if (guard && (authAtRead?.token !== guard.auth.token || authAtRead?.revision !== guard.auth.revision)) {
      throw new Error("認証が変わりました。Docsを開き直してから再度お試しください");
    }
    const tokenAtRead = guard ? authAtRead!.token : await getToken();
    const before = await getNodeRowAsync(id);
    assertDocsWritable(before);
    if (guard && (before?.workspaceId !== guard.workspaceId || (before?.projectId ?? null) !== guard.projectId)) {
      throw new Error("Docsの保存先が変わりました。開き直してから再度お試しください");
    }
    const expectedAuthScope = tokenAtRead ? getTokenAuthScope(tokenAtRead) : null;
    if ("projectId" in patch && (patch.projectId ?? null) !== (before?.projectId ?? null)) {
      // Project ownership is established by dedicated task/Project routes and
      // server-side ACLs.  An offline generic Docs edit must never rebind a
      // node across Projects (or detach it) and later replay that mutation.
      throw new Error("Docs nodeのProject所属は通常の更新では変更できません");
    }
    const now = new Date().toISOString();
    const localSet: Partial<typeof schema.knowledgeNodes.$inferInsert> = {
      updatedAt: now,
      dirty: true,
    };
    const payload: Record<string, unknown> = {};
    const titleProvided = "title" in patch && patch.title !== undefined;
    const bodyJsonProvided = "bodyJson" in patch && patch.bodyJson !== undefined;
    if (
      (titleProvided || (bodyJsonProvided
        && isExplicitBlankParagraph("", patch.bodyJson, before?.nodeType ?? "node")))
       && (before?.systemKey?.trim() === "project_information_root"
         || (before?.systemKey?.trim() ?? "").startsWith("project_information:"))
    ) {
      // Project metadata owns canonical-root titles.  Keep the local row
      // stable until the next authoritative pull rather than enqueuing a
      // generic rename/blank operation that the server must reject.
      return before ? toNode(before) : (await this.getNode(id))!;
    }
    const currentNodeType = before?.nodeType ?? "node";
    const wasExplicitBlank = before
      ? isExplicitBlankParagraph(before.title, before.bodyJson, currentNodeType)
      : false;
    const rawNextTitle = titleProvided ? (patch.title as string) : before?.title ?? "";
    const normalizedNextTitle = titleProvided
      ? rawNextTitle.trim().length === 0 ? "" : rawNextTitle
      : rawNextTitle;
    // Typed markdown/code labels are not outline paragraphs.  Do not turn a
    // cleared block label into a paragraph marker (which would discard its
    // block identity); retain its existing label instead.
    const nextTitle = titleProvided
      && normalizedNextTitle === ""
      && isEditableDocsBlockBody(before?.bodyJson)
      ? (before?.title?.trim() || "本文")
      : normalizedNextTitle;
    // A cleared ordinary paragraph remains a real, persistent blank row.  The
    // body marker is required in the same mutation as the empty title so the
    // server can distinguish it from a malformed/naked empty node.
    const requestedExplicitBlank = titleProvided
      && nextTitle === ""
      && currentNodeType === "node";
    if (titleProvided) {
      localSet.title = nextTitle;
      payload.title = nextTitle;
      // Keep the local cache and the queued mutation in the same state as the
      // canonical writer.  Previously ordinary title edits only changed
      // `title`; `body_text` was refreshed only for blank transitions, so a
      // synced paragraph such as Alpha -> Alpha_edited retained body_text=
      // Alpha until a later pull.
      const titleMirror = requestedExplicitBlank ? "" : nextTitle;
      localSet.bodyText = titleMirror;
      payload.body_text = titleMirror;
      if (requestedExplicitBlank) {
        const canonicalBody = blankParagraphBodyJson(
          bodyJsonProvided ? patch.bodyJson : before?.bodyJson,
        );
        localSet.bodyJson = canonicalBody;
        payload.body_json = canonicalBody;
      } else if (wasExplicitBlank && nextTitle !== "") {
        // Leaving a blank paragraph removes only the marker; retain any
        // unrelated body metadata and mirror the new title in body_text.
        const nextBody = clearBlankParagraphMarker(
          bodyJsonProvided ? patch.bodyJson : before?.bodyJson,
        );
        localSet.bodyJson = nextBody;
        payload.body_json = nextBody;
      }
    }
    if ("description" in patch && patch.description !== undefined) {
      localSet.description = patch.description;
      payload.description = patch.description;
    }
    if (bodyJsonProvided && !requestedExplicitBlank && !(wasExplicitBlank && titleProvided && patch.title !== "")) {
      localSet.bodyJson = patch.bodyJson as unknown;
      payload.body_json = patch.bodyJson;
    }
    if ("bodyText" in patch && patch.bodyText !== undefined && !titleProvided) {
      // Preserve the legacy bodyText-only contract.  Title edits above still
      // force the canonical title mirror; this branch is retained for the
      // existing body-only CAS/integrity paths that do not provide a title.
      const bodyText = requestedExplicitBlank ? "" : patch.bodyText;
      localSet.bodyText = bodyText;
      payload.body_text = bodyText;
    }
    if ("sourceRefs" in patch && patch.sourceRefs !== undefined) {
      const sourceRefs = sanitizeClipIngestSourceRefs(patch.sourceRefs);
      // Do not enqueue an empty/invalid provenance-only update.  Sending the
      // rejected input would make sync retry a known 400 forever; valid refs
      // are still forwarded as the optional top-level field.
      if (sourceRefs.length) payload.source_refs = sourceRefs;
    }
    if ("sortOrder" in patch && patch.sortOrder !== undefined) {
      localSet.sortOrder = patch.sortOrder;
      payload.sort_order = patch.sortOrder;
    }
    if ("projectId" in patch && patch.projectId !== undefined) {
      localSet.projectId = patch.projectId ?? null;
      payload.project_id = patch.projectId ?? null;
    }
    const tokenAvailable = Boolean(tokenAtRead);
    let queuedAuthScope: string | null = null;
    // Serialize the complete foreground Docs edit unit with conflict
    // adoption.  Without this coordinator boundary a server-adopt transaction
    // could commit between the live-row update and outbox merge, replacing the
    // newer local value in the live cache while the outbox still held it.
    await runForegroundSqliteWrite(async () => {
      const currentAuth = guard ? await getTokenSnapshot() : null;
      if (guard && (currentAuth?.token !== guard.auth.token || currentAuth?.revision !== guard.auth.revision)) {
        throw new Error("認証が変わりました。Docsを開き直してから再度お試しください");
      }
      const currentToken = guard ? currentAuth!.token : await getToken();
      if ((currentToken ? getTokenAuthScope(currentToken) : null) !== expectedAuthScope) {
        throw new Error("認証が変わりました。Docsを開き直してから再度お試しください");
      }
      const latest = await getNodeRow(id);
      assertDocsWritable(latest);
      if (docsScopeKeyForRow(latest) !== docsScopeKeyForRow(before)) {
        throw new Error("Docsの保存先が変わりました。開き直してから再度お試しください");
      }
      const scopeKey = docsScopeKeyForRow(latest);
      if (expectedAuthScope && scopeKey && schema.docsScopeMembership) {
        const membership = db.select().from(schema.docsScopeMembership).where(and(
          eq(schema.docsScopeMembership.authScope, expectedAuthScope),
          eq(schema.docsScopeMembership.scopeKey, scopeKey),
          eq(schema.docsScopeMembership.tableName, "knowledge_nodes"),
          eq(schema.docsScopeMembership.entityKey, id),
        )).get();
        // Canonical read-through preserves dirty content, so its ACL downgrade
        // may exist only in membership while the live row still looks writable.
        if (membership && (membership.state !== "active" || membership.readOnly === true
          || !["owner", "write"].includes(membership.access ?? ""))) {
          throw new Error("読み取り専用のDocsは編集できません");
        }
      }
      // An ACK may have committed while this edit waited for the writer.
      // Adopt its version only when the editable baseline is semantically
      // unchanged; a different remote body must still encounter CAS conflict.
      const beforeContent = before ? toNode(before) as unknown as Record<string, unknown> : null;
      const latestContent = latest ? toNode(latest) as unknown as Record<string, unknown> : null;
      const sameBaseline = beforeContent && latestContent && (
        matchesDocsStoredContent(beforeContent, latestContent)
        || (before!.serverUpdatedAt == null && before!.createdBy == null && before!.dirty
          && latest!.createdBy === expectedAuthScope?.slice("auth:".length)
          && matchesDocsStoredContent({ ...beforeContent,
            body_text: beforeContent.body_text ?? beforeContent.title,
            body_json: beforeContent.body_json ?? {},
          }, latestContent))
      );
      const baseline = sameBaseline ? latest : before;
      await db
        .update(schema.knowledgeNodes)
        .set(localSet)
        .where(eq(schema.knowledgeNodes.id, id));
      if (Object.keys(payload).length && tokenAvailable) {
        const opId = await enqueueOutbox({
          table: "knowledge_nodes",
          action: "update",
          entityId: id,
          payload,
          baseUpdatedAt: baseline?.serverUpdatedAt ?? null,
          basePayload: baseline ? toNode(baseline) : null,
          docsScopeKey: docsScopeKeyForRow(baseline),
          authScope: expectedAuthScope,
        });
        queuedAuthScope = await getOutboxMutationWakeScope(opId);
      }
    });
    const after = await getNodeRowAsync(id);
    const result = after ? toNode(after) : (await this.getNode(id))!;
    if (queuedAuthScope) notifyMutationQueued(queuedAuthScope);
    return result;
  },

  async moveNode(
    id: string,
    newParentId: string,
    sortOrder?: number,
    leaveReference?: boolean,
  ): Promise<void> {
    const db = getDb();
    const before = await getNodeRow(id);
    const newParent = await getNodeRow(newParentId);
    assertDocsWritable(before);
    assertDocsWritable(newParent);
    if (newParent?.archivedAt) throw new Error("アーカイブ済みnodeの下には移動できません");
    if ((before?.projectId ?? null) !== (newParent?.projectId ?? null)) {
      // The server rejects cross-Project reparenting.  Reject it before the
      // optimistic SQLite/root-page rewrite so an offline retry cannot leave a
      // permanent local hierarchy that the next pull must quarantine.
      throw new Error("異なるProject間ではDocs nodeを移動できません");
    }
    if (newParent?.systemKey?.trim() === "project_information_root") {
      throw new Error("案件情報hub直下への通常のDocs moveはできません");
    }
    const beforeNode = before ? toNode(before) : null;
    if (beforeNode && (beforeNode.system_key?.trim() === "project_information_root"
      || (beforeNode.system_key?.trim() ?? "").startsWith("project_information:"))) {
      throw new Error("案件情報の正本nodeは通常のDocs moveでは移動できません");
    }
    const nextRootPageId = newParent?.rootPageId ?? newParent?.id ?? newParentId;
    const now = new Date().toISOString();
    const nextSort =
      typeof sortOrder === "number"
        ? sortOrder
        : await nextSortOrder(newParentId);
    const placements = await db
      .select({ id: schema.knowledgeNodes.id, parentId: schema.knowledgeNodes.parentId })
      .from(schema.knowledgeNodes);
    const descendants: string[] = [];
    const pendingParents = [id];
    while (pendingParents.length) {
      const parentId = pendingParents.shift()!;
      for (const placement of placements) {
        if (placement.parentId !== parentId || descendants.includes(placement.id)) continue;
        descendants.push(placement.id);
        pendingParents.push(placement.id);
      }
    }
    await db
      .update(schema.knowledgeNodes)
      .set({ rootPageId: nextRootPageId })
      .where(inArray(schema.knowledgeNodes.id, [id, ...descendants]));
    await db
      .update(schema.knowledgeNodes)
      .set({ parentId: newParentId, sortOrder: nextSort, updatedAt: now, dirty: true })
      .where(eq(schema.knowledgeNodes.id, id));
    if (await hasToken()) {
      const payload: Record<string, unknown> = {
        parent_id: newParentId,
        sort_order: nextSort,
      };
      if (leaveReference) payload.leave_reference = true;
      const opId = await enqueueOutbox({
        table: "knowledge_nodes",
        action: "update",
        entityId: id,
        payload,
        baseUpdatedAt: before?.serverUpdatedAt ?? null,
        basePayload: before ? toNode(before) : null,
        docsScopeKey: docsScopeKeyForRow(before),
      });
      await notifyQueuedDocsMutation(opId);
    }
  },

  /** インデント: 直前の兄弟を新しい親にする。 */
  async indentNode(id: string): Promise<void> {
    const node = await getNodeRow(id);
    if (!node) return;
    const db = getDb();
    const siblings = node.parentId
      ? await db
          .select()
          .from(schema.knowledgeNodes)
          .where(
            and(
              eq(schema.knowledgeNodes.parentId, node.parentId),
              isNull(schema.knowledgeNodes.archivedAt),
            ),
          )
      : await db
          .select()
          .from(schema.knowledgeNodes)
          .where(
            and(
              isNull(schema.knowledgeNodes.parentId),
              isNull(schema.knowledgeNodes.archivedAt),
            ),
          );
    const ordered = siblings
      .map(toNode)
      .sort(sortBySortThenTitle)
      .map((n) => n.id);
    const index = ordered.indexOf(id);
    if (index <= 0) return; // 先頭はインデント不可
    const prevSiblingId = ordered[index - 1];
    await this.moveNode(id, prevSiblingId);
  },

  /** アウトデント: 祖父を新しい親にする。 */
  async outdentNode(id: string): Promise<void> {
    const node = await getNodeRow(id);
    if (!node || !node.parentId) return; // トップレベルはアウトデント不可
    const parent = await getNodeRow(node.parentId);
    if (!parent) return;
    assertDocsWritable(node);
    assertDocsWritable(parent);
    if (!parent.parentId) {
      // 親がトップレベル → 自身もトップレベルへ
      const db = getDb();
      const before = node;
      const now = new Date().toISOString();
      const nextSort = await nextSortOrder(null);
      await db
        .update(schema.knowledgeNodes)
        .set({ parentId: null, sortOrder: nextSort, updatedAt: now, dirty: true })
        .where(eq(schema.knowledgeNodes.id, id));
      if (await hasToken()) {
        const opId = await enqueueOutbox({
          table: "knowledge_nodes",
          action: "update",
          entityId: id,
          payload: { parent_id: null, sort_order: nextSort },
          baseUpdatedAt: before.serverUpdatedAt ?? null,
          basePayload: toNode(before),
          docsScopeKey: docsScopeKeyForRow(before),
        });
        await notifyQueuedDocsMutation(opId);
      }
      return;
    }
    await this.moveNode(id, parent.parentId);
  },

  async archiveNode(id: string): Promise<void> {
    const db = getDb();
    const before = await getNodeRow(id);
    assertDocsWritable(before);
    const beforeNode = before ? toNode(before) : null;
    if (beforeNode && (beforeNode.system_key?.trim() === "project_information_root"
      || (beforeNode.system_key?.trim() ?? "").startsWith("project_information:"))) {
      throw new Error("案件情報の正本nodeは通常のDocs archiveでは変更できません");
    }
    const now = new Date().toISOString();
    // The server archives the complete subtree.  Mirror that closure locally
    // so a mobile outline cannot show active descendants after an offline
    // archive request (the single outbox operation remains the root delete).
    const placements = await db
      .select({
        id: schema.knowledgeNodes.id,
        parentId: schema.knowledgeNodes.parentId,
        archivedAt: schema.knowledgeNodes.archivedAt,
        dirty: schema.knowledgeNodes.dirty,
      })
      .from(schema.knowledgeNodes);
    const descendants: string[] = [];
    const pending = [id];
    while (pending.length > 0) {
      const parentId = pending.shift()!;
      for (const row of placements) {
        if (row.parentId !== parentId || row.id === id || descendants.includes(row.id)) continue;
        descendants.push(row.id);
        pending.push(row.id);
      }
    }
    await db
      .update(schema.knowledgeNodes)
      .set({ archivedAt: now, updatedAt: now, dirty: true })
      .where(inArray(schema.knowledgeNodes.id, [id, ...descendants]));
    if (await hasToken()) {
      const archivedNodeIds = [id, ...descendants];
      const previousArchivedAt = Object.fromEntries(
        placements
          .filter((row) => archivedNodeIds.includes(row.id))
          .map((row) => [row.id, row.archivedAt ?? null]),
      );
      const previousDirty = Object.fromEntries(
        placements
          .filter((row) => archivedNodeIds.includes(row.id))
          .map((row) => [row.id, row.dirty === true]),
      );
      const opId = await enqueueOutbox({
        table: "knowledge_nodes",
        action: "delete",
        entityId: id,
        // Keep the optimistic closure snapshot with the operation.  If the
        // server rejects the archive (for example an ancestor contains a
        // protected Project pointer), sync can restore exactly the prior
        // archived state instead of leaving a hidden local ghost.
        payload: {
          archived_node_ids: archivedNodeIds,
          previous_archived_at: previousArchivedAt,
          previous_dirty: previousDirty,
          archive_updated_at: now,
        },
        baseUpdatedAt: before?.serverUpdatedAt ?? null,
        basePayload: before ? toNode(before) : null,
        docsScopeKey: docsScopeKeyForRow(before),
      });
      await notifyQueuedDocsMutation(opId);
    }
  },

  async addTag(
    nodeId: string,
    opts: { supertagId?: string; name?: string },
  ): Promise<void> {
    const db = getDb();
    const tokenAvailable = await hasToken();
    let opId: string | null = null;
    // Live-row write and outbox merge are one foreground unit so a delayed ACK
    // projection cannot interleave between them.
    await runForegroundSqliteWrite(async () => {
      const node = await getNodeRow(nodeId);
      assertDocsWritable(node);
      const now = new Date().toISOString();
      const before = opts.supertagId
        ? (
            await db
              .select()
              .from(schema.knowledgeNodeSupertags)
              .where(
                and(
                  eq(schema.knowledgeNodeSupertags.nodeId, nodeId),
                  eq(schema.knowledgeNodeSupertags.supertagId, opts.supertagId),
                ),
              )
          )[0]
        : undefined;
      // supertagId が既知なら楽観的にローカル反映。name のみ（新規タグ）はサーバ
      // 解決に委ね、pull で回収する。
      if (opts.supertagId) {
        await db
          .insert(schema.knowledgeNodeSupertags)
          .values({
            nodeId,
            supertagId: opts.supertagId,
            createdAt: now,
            updatedAt: now,
            dirty: true,
            createdBy: null,
          })
          .onConflictDoUpdate({
            target: [
              schema.knowledgeNodeSupertags.nodeId,
              schema.knowledgeNodeSupertags.supertagId,
            ],
            set: { createdAt: now, updatedAt: now, dirty: true },
          });
      }
      if (tokenAvailable) {
        const key = opts.supertagId ?? "new";
        opId = await enqueueOutbox({
          table: "knowledge_node_supertags",
          action: "create",
          entityId: `${nodeId}:${key}`,
          payload: {
            node_id: nodeId,
            ...(opts.supertagId ? { supertag_id: opts.supertagId } : {}),
            ...(opts.name ? { name: opts.name } : {}),
          },
          baseUpdatedAt: before?.serverUpdatedAt ?? null,
          basePayload: before ?? null,
          docsScopeKey: docsScopeKeyForRow(node),
        });
      }
    });
    // notifyQueuedDocsMutation uses its own write unit; call it after ours ends.
    if (opId) await notifyQueuedDocsMutation(opId);
  },

  async removeTag(nodeId: string, supertagId: string): Promise<void> {
    const db = getDb();
    const tokenAvailable = await hasToken();
    let opId: string | null = null;
    await runForegroundSqliteWrite(async () => {
      const node = await getNodeRow(nodeId);
      assertDocsWritable(node);
      const before = (
        await db
          .select()
          .from(schema.knowledgeNodeSupertags)
          .where(
            and(
              eq(schema.knowledgeNodeSupertags.nodeId, nodeId),
              eq(schema.knowledgeNodeSupertags.supertagId, supertagId),
            ),
          )
      )[0];
      await db
        .delete(schema.knowledgeNodeSupertags)
        .where(
          and(
            eq(schema.knowledgeNodeSupertags.nodeId, nodeId),
            eq(schema.knowledgeNodeSupertags.supertagId, supertagId),
          ),
        );
      if (tokenAvailable) {
        opId = await enqueueOutbox({
          table: "knowledge_node_supertags",
          action: "delete",
          entityId: `${nodeId}:${supertagId}`,
          payload: { node_id: nodeId, supertag_id: supertagId },
          baseUpdatedAt: before?.serverUpdatedAt ?? null,
          basePayload: before ?? null,
          docsScopeKey: docsScopeKeyForRow(node),
        });
      }
    });
    if (opId) await notifyQueuedDocsMutation(opId);
  },

  async setField(
    nodeId: string,
    fieldId: string,
    value: unknown,
  ): Promise<void> {
    const db = getDb();
    const tokenAvailable = await hasToken();
    let opId: string | null = null;
    await runForegroundSqliteWrite(async () => {
      const node = await getNodeRow(nodeId);
      assertDocsWritable(node);
      const now = new Date().toISOString();
      const before = (
        await db
          .select()
          .from(schema.knowledgeFieldValues)
          .where(
            and(
              eq(schema.knowledgeFieldValues.nodeId, nodeId),
              eq(schema.knowledgeFieldValues.fieldId, fieldId),
            ),
          )
      )[0];
      const isEmpty = value === null || value === undefined || value === "";
      if (isEmpty) {
        // 空値はローカルから削除（サーバも update→delete にマップ）。
        await db
          .delete(schema.knowledgeFieldValues)
          .where(
            and(
              eq(schema.knowledgeFieldValues.nodeId, nodeId),
              eq(schema.knowledgeFieldValues.fieldId, fieldId),
            ),
          );
      } else {
        // 型別の派生列はサーバ権威。ローカルは即時表示用に best-effort で格納。
        // checkbox はサーバ格納形（value_json = { value: bool }）に合わせる。
        const valueText = typeof value === "string" ? value : null;
        const valueNumber = typeof value === "number" ? value : null;
        const valueJson =
          typeof value === "boolean" ? { value } : (value as unknown);
        await db
          .insert(schema.knowledgeFieldValues)
          .values({
            nodeId,
            fieldId,
            valueJson,
            valueText,
            valueNumber,
            valueDatetime: null,
            targetNodeId: null,
            updatedAt: now,
            serverUpdatedAt: before?.serverUpdatedAt ?? null,
            dirty: true,
            updatedBy: null,
          })
          .onConflictDoUpdate({
            target: [
              schema.knowledgeFieldValues.nodeId,
              schema.knowledgeFieldValues.fieldId,
            ],
            set: {
              valueJson,
              valueText,
              valueNumber,
              updatedAt: now,
              dirty: true,
            },
          });
      }
      if (tokenAvailable) {
        opId = await enqueueOutbox({
          table: "knowledge_field_values",
          action: "update",
          entityId: `${nodeId}:${fieldId}`,
          payload: { node_id: nodeId, field_id: fieldId, value },
          baseUpdatedAt: before?.serverUpdatedAt ?? null,
          basePayload: before ?? null,
          docsScopeKey: docsScopeKeyForRow(node),
        });
      }
    });
    if (opId) await notifyQueuedDocsMutation(opId);
  },

  async createSupertag(input: {
    name: string;
    definitionRole?: "label" | "record_schema";
    baseType?: string;
    color?: string;
    icon?: string;
  }): Promise<DocsSupertag> {
    const id = randomId();
    const now = new Date().toISOString();
    const supertag: DocsSupertag = {
      id,
      workspace_id: null,
      parent_supertag_id: null,
      system_key: null,
      definition_role: input.definitionRole ?? "label",
      name: input.name,
      base_type: input.baseType ?? null,
      description: null,
      icon: input.icon ?? null,
      color: input.color ?? null,
      template_json: null,
      pinned_field_ids: [],
      config_json: null,
      title_template: null,
      ai_instructions: null,
      created_at: now,
      updated_at: now,
    };
    await applyRemoteDocsSupertags([supertag]);
    const db = getDb();
    await db
      .update(schema.knowledgeSupertags)
      .set({ dirty: true, serverUpdatedAt: null })
      .where(eq(schema.knowledgeSupertags.id, id));
    if (await hasToken()) {
      const opId = await enqueueOutbox({
        table: "knowledge_supertags",
        action: "create",
        entityId: id,
        payload: {
          id,
          name: input.name,
          definition_role: input.definitionRole ?? "label",
          base_type: input.baseType ?? null,
          color: input.color ?? null,
          icon: input.icon ?? null,
        },
      });
      await notifyQueuedDocsMutation(opId);
    }
    return supertag;
  },
};

/** Restore the local optimistic archive when the server rejects the delete.
 * The operation payload contains the exact closure snapshot captured by
 * archiveNode; older outbox rows fall back to the root id and a null prior
 * archive timestamp. */
export function rollbackDocsArchiveOptimisticInWriter(
  w: SqliteWriter,
  tx: SqliteHandle,
  entityId: string,
  rawPayload: unknown,
): void {
  assertActiveWriter(w);
  let payload: Record<string, unknown> = {};
  if (typeof rawPayload === "string") {
    try {
      const parsed = JSON.parse(rawPayload);
      if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) {
        payload = parsed as Record<string, unknown>;
      }
    } catch {
      payload = {};
    }
  } else if (rawPayload && typeof rawPayload === "object" && !Array.isArray(rawPayload)) {
    payload = rawPayload as Record<string, unknown>;
  }
  const ids = Array.isArray(payload.archived_node_ids)
    ? payload.archived_node_ids.filter((value): value is string => typeof value === "string" && Boolean(value))
    : [entityId];
  const archivedAtById = payload.previous_archived_at && typeof payload.previous_archived_at === "object"
    ? payload.previous_archived_at as Record<string, unknown>
    : {};
  const dirtyById = payload.previous_dirty && typeof payload.previous_dirty === "object"
    ? payload.previous_dirty as Record<string, unknown>
    : {};
  const archiveUpdatedAt = typeof payload.archive_updated_at === "string"
    ? payload.archive_updated_at
    : null;
  for (const id of [...new Set(ids)]) {
    const [current] = tx
      .select({
        archivedAt: schema.knowledgeNodes.archivedAt,
        updatedAt: schema.knowledgeNodes.updatedAt,
        dirty: schema.knowledgeNodes.dirty,
      })
      .from(schema.knowledgeNodes)
      .where(eq(schema.knowledgeNodes.id, id))
      .all();
    // A newer local edit may have merged into the same outbox operation while
    // the delete was in flight.  Do not roll that edit back; leave it dirty so
    // the conflict/retry path can surface it to the user.
    const hasNewerLocalEdit = Boolean(
      archiveUpdatedAt
      && current
      && current.archivedAt === archiveUpdatedAt
      && current.updatedAt !== archiveUpdatedAt,
    );
    // A newer edit keeps the optimistic archive timestamp but must become
    // visible again when the delete is rejected.  Preserve its dirty bit and
    // content; only an untouched archive restores the previous dirty state.
    if (archiveUpdatedAt && current && current.archivedAt !== archiveUpdatedAt) continue;
    const previousArchivedAt = archivedAtById[id];
    const archivedAt = previousArchivedAt === null || typeof previousArchivedAt === "string"
      ? previousArchivedAt as string | null
      : null;
    const dirty = hasNewerLocalEdit
      ? current?.dirty === true
      : typeof dirtyById[id] === "boolean" ? Boolean(dirtyById[id]) : false;
    tx.update(schema.knowledgeNodes)
      .set({ archivedAt, dirty })
      .where(eq(schema.knowledgeNodes.id, id))
      .run();
  }
}

export async function rollbackDocsArchiveOptimistic(
  entityId: string,
  rawPayload: unknown,
): Promise<void> {
  await runBackgroundSqliteWrite((w) =>
    getDb().transaction((tx) =>
      rollbackDocsArchiveOptimisticInWriter(w, tx, entityId, rawPayload),
    ),
  );
}

function sortBySortThenTitle(a: DocsNode, b: DocsNode): number {
  const aSort =
    typeof a.sort_order === "number" ? a.sort_order : Number.POSITIVE_INFINITY;
  const bSort =
    typeof b.sort_order === "number" ? b.sort_order : Number.POSITIVE_INFINITY;
  if (aSort !== bSort) return aSort - bSort;
  return String(a.title ?? "").localeCompare(String(b.title ?? ""));
}
