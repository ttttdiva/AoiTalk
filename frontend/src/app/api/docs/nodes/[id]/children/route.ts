import { NextRequest, NextResponse } from "next/server";
import { and, asc, eq, gt, inArray, isNull, ne, or, sql } from "drizzle-orm";
import { db } from "@/db";
import {
  knowledgeFieldValues,
  knowledgeFields,
  knowledgeAttachments,
  knowledgeNodes,
  knowledgeNodePlacements,
  knowledgeNodeSupertags,
  knowledgeSupertags,
} from "@/db/schema";
import { getSession } from "@/lib/auth";
import {
  decodeDocsChildrenCursor,
  docsChildPageSize,
  encodeDocsChildrenCursor,
} from "@/lib/docs-children-pagination";
import {
  getKnowledgeNodeChildMetadata,
  getDocsChildAccessMap,
  docsNodeNotLegacyEmailBlank,
  docsNodeVisibleOrBridge,
  serializeFieldValue,
  serializeNode,
  serializeNodePlacement,
  serializeNodeSupertag,
} from "@/lib/server/knowledge-docs-utils";
import { jsonWithConditional } from "@/lib/server/http-cache";

type ChildItem = {
  itemId: string;
  sortOrder: number;
  nodeId: string;
  placement: typeof knowledgeNodePlacements.$inferSelect | null;
};

function outlineBodyJson(value: unknown) {
  if (!value || typeof value !== "object" || Array.isArray(value)) return {};
  const source = value as Record<string, unknown>;
  const body = Object.fromEntries(
    ["format", "block_type", "checked", "blank"]
      .filter((key) => key in source)
      .map((key) => [key, source[key]]),
  ) as Record<string, unknown>;
  // Multiline imported content is a regular editable typed block. Keep only
  // its public contract in the lightweight outline response; legacy
  // verbatim_* keys are intentionally never sent to the UI.
  if (
    source.format === "doc_block"
    && (source.block_type === "markdown" || source.block_type === "code")
    && typeof source.content === "string"
  ) {
    body.content = source.content.replace(/\r\n?/g, "\n");
    if (typeof source.label === "string") body.label = source.label;
    if (source.clip_ingest && typeof source.clip_ingest === "object" && !Array.isArray(source.clip_ingest)) {
      body.clip_ingest = source.clip_ingest;
    }
  }
  return body;
}

function hasDeferredDetails(node: ReturnType<typeof serializeNode>) {
  const body = node.body_json;
  return Boolean(body.bookmark);
}

function serializeOutlineNode(serialized: ReturnType<typeof serializeNode>) {
  return {
    ...serialized,
    body_json: outlineBodyJson(serialized.body_json),
    body_text: "",
  };
}

export async function GET(
  request: NextRequest,
  { params }: { params: Promise<{ id: string }> },
) {
  const user = await getSession();
  if (!user) return NextResponse.json({ detail: "認証が必要です" }, { status: 401 });

  const { id } = await params;
  const access = (await getDocsChildAccessMap([id], user, "tree")).get(id);
  if (!access) {
    return NextResponse.json({ detail: "nodeが見つからないか権限がありません" }, { status: 404 });
  }

  const rawCursor = request.nextUrl.searchParams.get("cursor");
  const cursor = decodeDocsChildrenCursor(rawCursor);
  if (rawCursor && !cursor) {
    return NextResponse.json({ detail: "cursorが不正です" }, { status: 400 });
  }
  const limit = docsChildPageSize(request.nextUrl.searchParams.get("limit"));
  // Do not pre-filter by project membership. A personal node may be
  // explicitly shared even when its project_id is inaccessible to the
  // recipient; the batch ACL below is the final authority.
  const candidateLimit = limit + 1;
  const nodeSort = sql<number>`coalesce(${knowledgeNodes.sortOrder}, 0)`;
  const placementSort = sql<number>`coalesce(${knowledgeNodePlacements.sortOrder}, 0)`;
  // Keep an invisible legacy blank parent in the lazy-load payload when it
  // has meaningful descendants; the client hoists those descendants instead
  // of making the subtree unreachable.
  const nodeVisibleOrBridge = docsNodeVisibleOrBridge(access.workspace.id);
  const notLegacyEmailBlank = docsNodeNotLegacyEmailBlank(access.workspace.id);
  type StreamCursor = { sortOrder: number; itemId: string } | null;
  const nodeCursorCondition = (after: StreamCursor) => after
    ? or(
        gt(nodeSort, after.sortOrder),
        and(eq(nodeSort, after.sortOrder), gt(knowledgeNodes.id, after.itemId)),
      )
    : undefined;
  const placementCursorCondition = (after: StreamCursor) => after
    ? or(
        gt(placementSort, after.sortOrder),
        and(eq(placementSort, after.sortOrder), gt(knowledgeNodePlacements.id, after.itemId)),
      )
    : undefined;
  const fetchDirectRows = (after: StreamCursor) => db
    .select({ id: knowledgeNodes.id, sortOrder: knowledgeNodes.sortOrder })
    .from(knowledgeNodes)
    .where(and(
      eq(knowledgeNodes.docsLibraryId, access.workspace.id),
      eq(knowledgeNodes.parentId, id),
      isNull(knowledgeNodes.archivedAt),
      nodeVisibleOrBridge,
      notLegacyEmailBlank,
      nodeCursorCondition(after),
    ))
    .orderBy(asc(nodeSort), asc(knowledgeNodes.id))
    .limit(candidateLimit);
  const fetchPlacementRows = (after: StreamCursor) => db
    .select({ placement: knowledgeNodePlacements })
    .from(knowledgeNodePlacements)
    .innerJoin(knowledgeNodes, eq(knowledgeNodePlacements.nodeId, knowledgeNodes.id))
    .where(and(
      eq(knowledgeNodePlacements.parentNodeId, id),
      eq(knowledgeNodes.docsLibraryId, access.workspace.id),
      // A structural child is already represented by the direct stream.  Do
      // not emit its placement twin: because the two streams have independent
      // cursors, allowing both can duplicate one node across page boundaries.
      or(isNull(knowledgeNodes.parentId), ne(knowledgeNodes.parentId, id)),
      isNull(knowledgeNodes.archivedAt),
      nodeVisibleOrBridge,
      notLegacyEmailBlank,
      placementCursorCondition(after),
    ))
    .orderBy(asc(placementSort), asc(knowledgeNodePlacements.id))
    .limit(candidateLimit);

  // Both streams start at the same keyset boundary. Only the first
  // candidateLimit merged keys are guaranteed to precede both unseen tails.
  const permissionByNodeId = new Map<string, "owner" | "read" | "write">();
  const selected: ChildItem[] = [];
  let lastExamined: StreamCursor = cursor;
  let hasMore = false;
  while (selected.length < limit) {
    const [directRows, placementRows] = await Promise.all([
      fetchDirectRows(lastExamined),
      fetchPlacementRows(lastExamined),
    ]);
    const candidates: ChildItem[] = [
      ...directRows.map((node) => ({
        itemId: node.id,
        sortOrder: node.sortOrder ?? 0,
        nodeId: node.id,
        placement: null,
      })),
      ...placementRows.map(({ placement }) => ({
        itemId: placement.id,
        sortOrder: placement.sortOrder ?? 0,
        nodeId: placement.nodeId,
        placement,
      })),
    ];
    candidates.sort((a, b) => a.sortOrder - b.sortOrder || a.itemId.localeCompare(b.itemId));
    const batch = candidates.slice(0, candidateLimit);
    if (!batch.length) {
      hasMore = false;
      break;
    }
    const grants = await getDocsChildAccessMap(batch.map((item) => item.nodeId), user, "tree");
    for (const item of batch) {
      lastExamined = { sortOrder: item.sortOrder, itemId: item.itemId };
      const grant = grants.get(item.nodeId);
      if (grant?.workspace.id !== access.workspace.id || permissionByNodeId.has(item.nodeId)) continue;
      permissionByNodeId.set(item.nodeId, grant.permission);
      selected.push(item);
      if (selected.length === limit) break;
    }
    // A full page always leaves the lookahead key unconsumed. On a
    // shorter fetch both streams ended, but we may have stopped mid-batch.
    hasMore = candidates.length >= candidateLimit || batch.at(-1)?.itemId !== lastExamined?.itemId;
    if (!hasMore) break;
  }
  const nextCursor = hasMore && lastExamined ? encodeDocsChildrenCursor(lastExamined) : null;
  const selectedIds = selected.map((item) => item.nodeId);
  // The encrypted JSON contains editable block content and checkbox state.
  // Read it once for the authorized page only. Outline never uses body_text.
  const outlineRows = selectedIds.length
    ? await db.select({
        id: knowledgeNodes.id,
        docsLibraryId: knowledgeNodes.docsLibraryId,
        parentId: knowledgeNodes.parentId,
        rootPageId: knowledgeNodes.rootPageId,
        projectId: knowledgeNodes.projectId,
        systemKey: knowledgeNodes.systemKey,
        isExplicitBlank: knowledgeNodes.isExplicitBlank,
        title: knowledgeNodes.title,
        aliases: knowledgeNodes.aliases,
        description: knowledgeNodes.description,
        bodyJson: knowledgeNodes.bodyJson,
        nodeType: knowledgeNodes.nodeType,
        displayProps: knowledgeNodes.displayProps,
        queryJson: knowledgeNodes.queryJson,
        viewJson: knowledgeNodes.viewJson,
        dayDate: knowledgeNodes.dayDate,
        sortOrder: knowledgeNodes.sortOrder,
        createdBy: knowledgeNodes.createdBy,
        updatedBy: knowledgeNodes.updatedBy,
        createdAt: knowledgeNodes.createdAt,
        updatedAt: knowledgeNodes.updatedAt,
        archivedAt: knowledgeNodes.archivedAt,
      }).from(knowledgeNodes).where(and(
        inArray(knowledgeNodes.id, selectedIds),
        eq(knowledgeNodes.docsLibraryId, access.workspace.id),
        isNull(knowledgeNodes.archivedAt),
      ))
    : [];
  const rowsById = new Map(outlineRows.map((node) => [node.id, node]));
  const nodes = selectedIds.flatMap((nodeId) => rowsById.get(nodeId) ?? []);
  const nodeIds = nodes.map((node) => node.id);
  const [nodeSupertags, childMetadata, fieldValueRows, attachmentRows] = await Promise.all([
    nodeIds.length
      ? db
          .select({
            relation: knowledgeNodeSupertags,
            supertagWorkspaceId: knowledgeSupertags.docsLibraryId,
          })
          .from(knowledgeNodeSupertags)
          .innerJoin(knowledgeSupertags, eq(knowledgeNodeSupertags.supertagId, knowledgeSupertags.id))
          .where(
            and(
              inArray(knowledgeNodeSupertags.nodeId, nodeIds),
              eq(knowledgeSupertags.docsLibraryId, access.workspace.id),
            ),
          )
          .then((rows) => rows
            .filter((row) => row.supertagWorkspaceId === access.workspace.id)
            .map((row) => row.relation))
      : Promise.resolve([]),
    getKnowledgeNodeChildMetadata(
      access.workspace.id,
      nodeIds,
      null,
      false,
      user,
    ),
    nodeIds.length
      ? db
          .select({
            value: knowledgeFieldValues,
            fieldWorkspaceId: knowledgeFields.docsLibraryId,
          })
          .from(knowledgeFieldValues)
          .innerJoin(knowledgeFields, eq(knowledgeFieldValues.fieldId, knowledgeFields.id))
          .where(
            and(
              inArray(knowledgeFieldValues.nodeId, nodeIds),
              eq(knowledgeFields.docsLibraryId, access.workspace.id),
            ),
          )
          .then((rows) => rows
            .filter((row) => row.fieldWorkspaceId === access.workspace.id)
            .map((row) => row.value))
      : Promise.resolve([]),
    nodeIds.length
      ? db.select({ nodeId: knowledgeAttachments.nodeId }).from(knowledgeAttachments).where(inArray(knowledgeAttachments.nodeId, nodeIds))
      : Promise.resolve([]),
  ]);
  const targetIds = Array.from(new Set(
    fieldValueRows
      .map((value) => value.targetNodeId)
      .filter((value): value is string => Boolean(value)),
  ));
  const targetAccessById = await getDocsChildAccessMap(targetIds, user, "reference", true);
  const visibleFieldValueRows = fieldValueRows.filter(
    (value) => !value.targetNodeId || targetAccessById.get(value.targetNodeId)?.workspace.id === access.workspace.id,
  );
  const serializedNodes = nodes.map((node) => {
    const full = serializeNode(node);
    const withPermission = { ...full, permission: permissionByNodeId.get(node.id) };
    return { full: withPermission, outline: serializeOutlineNode(withPermission) };
  });
  const hasDetailsIds = Array.from(new Set([
    ...serializedNodes.filter(({ full }) => hasDeferredDetails(full)).map(({ full }) => full.id),
    ...visibleFieldValueRows.map((row) => row.nodeId),
    ...attachmentRows.map((row) => row.nodeId),
  ]));
  const childCountByParent = childMetadata.childCountByParent;

  return jsonWithConditional(request, {
    parent_node_id: id,
    nodes: serializedNodes.map(({ outline }) => outline),
    node_supertags: nodeSupertags.map(serializeNodeSupertag),
    field_values: visibleFieldValueRows.map(serializeFieldValue),
    placements: selected.flatMap((item) => item.placement && rowsById.has(item.nodeId) ? [serializeNodePlacement(item.placement)] : []),
    has_children_ids: childMetadata.hasChildrenIds,
    child_count_by_parent: childCountByParent,
    has_details_ids: hasDetailsIds,
    loaded_children_parent_ids: rawCursor ? [] : [id],
    children_next_cursor_by_parent: { [id]: nextCursor },
    next_cursor: nextCursor,
  });
}
