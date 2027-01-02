package com.aoitalk.mobile.docs

import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateMapOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.text.TextRange
import androidx.compose.ui.text.input.TextFieldValue
import com.aoitalk.mobile.MobileClient
import com.aoitalk.mobile.RequestError
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.launch
import org.json.JSONObject
import kotlin.math.abs

internal fun sortOrderBetween(left: Double?, right: Double?): Double? {
    if (left != null && !left.isFinite()) return null
    if (right != null && !right.isFinite()) return null
    val value = when {
        left == null && right == null -> 1.0
        left == null -> {
            val cand = right!! - 1.0
            if (cand < right) cand else right - maxOf(1.0, abs(right) * 1e-6)
        }
        right == null -> {
            val cand = left + 1.0
            if (cand > left) cand else left + maxOf(1.0, abs(left) * 1e-6)
        }
        else -> left + (right - left) / 2.0
    }
    if (!value.isFinite()) return null
    if (left != null && value <= left) return null
    if (right != null && value >= right) return null
    return value
}

internal fun computeInsertSortOrder(
    siblings: List<Node>,
    insertIndex: Int,
    hasMore: Boolean,
    nextPageFirstSortOrder: Double? = null,
): Double? {
    if (insertIndex < 0 || insertIndex > siblings.size) return null
    val left = if (insertIndex > 0) siblings[insertIndex - 1].sortOrder else null
    val right = when {
        insertIndex < siblings.size -> siblings[insertIndex].sortOrder
        hasMore -> nextPageFirstSortOrder ?: return null
        else -> null
    }
    return sortOrderBetween(left, right)
}

internal sealed interface SortOrderResult {
    data class Ready(
        val insertOrder: Double,
        val siblingUpdates: List<Pair<Node, Double>> = emptyList(),
    ) : SortOrderResult

    data object NeedsNextPage : SortOrderResult
    data object Impossible : SortOrderResult
}

internal fun planSortOrderForInsert(
    siblings: List<Node>,
    insertIndex: Int,
    hasMore: Boolean,
    nextPageFirstSortOrder: Double? = null,
): SortOrderResult {
    if (insertIndex < 0 || insertIndex > siblings.size) return SortOrderResult.Impossible
    val left = if (insertIndex > 0) siblings[insertIndex - 1].sortOrder else null
    val right = when {
        insertIndex < siblings.size -> siblings[insertIndex].sortOrder
        hasMore -> nextPageFirstSortOrder ?: return SortOrderResult.NeedsNextPage
        else -> null
    }
    val direct = sortOrderBetween(left, right)
    if (direct != null) return SortOrderResult.Ready(direct)

    // Shift only the minimal dense trailing run after the insertion point,
    // matching server src/api/docs_outline.py edit_outline.
    if (left == null) return SortOrderResult.Impossible
    val anchor = left
    val run = mutableListOf<Node>()
    for (i in insertIndex until siblings.size) {
        run.add(siblings[i])
        val outer = when {
            i + 1 < siblings.size -> siblings[i + 1].sortOrder
            hasMore -> nextPageFirstSortOrder ?: return SortOrderResult.NeedsNextPage
            else -> null
        }
        if (outer != null && outer <= anchor) continue
        val gap = if (outer != null) (outer - anchor) / (run.size + 2) else 1.0
        val keys = List(run.size + 1) { k -> anchor + gap * (k + 1) }
        val bounds = buildList {
            add(anchor)
            addAll(keys)
            if (outer != null) add(outer)
        }
        if (bounds.all { it.isFinite() } && bounds.zipWithNext().all { (a, b) -> b > a }) {
            return SortOrderResult.Ready(
                insertOrder = keys.first(),
                siblingUpdates = run.zip(keys.drop(1)),
            )
        }
    }
    return if (hasMore) SortOrderResult.NeedsNextPage else SortOrderResult.Impossible
}

internal fun computeOutlineScrollIndex(
    rows: List<OutlineRow>,
    targetId: String,
    totalItemsCount: Int,
): Int? {
    val rowIndex = rows.indexOfFirst { !it.footer && it.node.id == targetId }
    if (rowIndex < 0) return null
    val rowsStart = (totalItemsCount - 1 - rows.size).coerceAtLeast(1)
    val maxIndex = (totalItemsCount - 1).coerceAtLeast(rowsStart + rowIndex)
    return (rowsStart + rowIndex).coerceIn(0, maxIndex)
}

internal fun findIndentPreviousSibling(row: OutlineRow): Node? {
    if (row.footer) return null
    val index = row.owner.nodes.indexOfFirst { it.id == row.node.id }
    if (index <= 0) return null
    return row.owner.nodes[index - 1]
}

internal fun canIndentRow(row: OutlineRow, isLocalDraft: Boolean = false): Boolean {
    if (row.footer || row.node.typed) return false
    if (!isLocalDraft && (!row.node.edit || !row.node.move)) return false
    val prev = findIndentPreviousSibling(row) ?: return false
    if (!prev.add) return false
    if (!isLocalDraft && (prev.library != row.node.library || prev.project != row.node.project)) return false
    return true
}

internal fun findOutdentTarget(
    row: OutlineRow,
    rows: List<OutlineRow>,
    rootParentId: String?,
): Pair<DocsBranch, Int>? {
    if (row.footer || row.depth <= 0) return null
    val parentId = row.owner.parent?.id ?: return null
    if (parentId == rootParentId) return null
    val parentRow = rows.firstOrNull { !it.footer && it.node.id == parentId } ?: return null
    val grandOwner = parentRow.owner
    val parentIndex = grandOwner.nodes.indexOfFirst { it.id == parentId }
    if (parentIndex < 0) return null
    return grandOwner to (parentIndex + 1)
}

internal fun canOutdentRow(
    row: OutlineRow,
    rows: List<OutlineRow>,
    rootParentId: String?,
    isLocalDraft: Boolean = false,
): Boolean {
    if (row.footer || row.node.typed) return false
    if (!isLocalDraft && (!row.node.edit || !row.node.move)) return false
    val (grandOwner, _) = findOutdentTarget(row, rows, rootParentId) ?: return false
    val grandParent = grandOwner.parent ?: return false
    if (!grandParent.add) return false
    if (!isLocalDraft && (grandParent.library != row.node.library || grandParent.project != row.node.project)) return false
    return true
}

internal fun syntheticDraftNode(id: String, parent: Node, sortOrder: Double, title: String = ""): Node {
    val body = JSONObject().put("format", "doc_block").put("block_type", "paragraph")
    val isEmpty = title.isBlank()
    if (isEmpty) body.put("blank", true)
    val raw = JSONObject()
        .put("id", id)
        .put("node_type", "node")
        .put("title", if (isEmpty) "" else title)
        .put("parent_id", parent.id)
        .put("project_id", parent.project)
        .put("docs_library_id", parent.library)
        .put("permission", parent.raw.str("permission").ifBlank { "write" })
        .put("updated_at", "")
        .put("sort_order", sortOrder)
        .put("body_json", body)
    if (isEmpty) raw.put("is_explicit_blank", true)
    return Node(raw)
}

internal data class EnterSplitPlan(
    val left: String,
    val right: String,
    val insertBefore: Boolean,
    val splitText: Boolean,
)

internal fun planEnterSplit(text: String, selectionStart: Int, selectionEnd: Int): EnterSplitPlan {
    val start = minOf(selectionStart, selectionEnd).coerceIn(0, text.length)
    val end = maxOf(selectionStart, selectionEnd).coerceIn(start, text.length)
    val left = text.substring(0, start)
    val right = text.substring(end)
    val insertBefore = start == 0 && end == 0 && text.isNotBlank()
    val splitText = start > 0 && end < text.length && left.isNotBlank() && right.isNotBlank()
    return EnterSplitPlan(left, right, insertBefore, splitText)
}

internal class OutlineSession(
    private val scope: CoroutineScope,
    private val client: MobileClient,
    private val edits: InlineEdits,
    private val tree: DocTree,
    private val getRootPage: () -> DocsBranch,
    private val setRootPage: (DocsBranch) -> Unit,
    private val loadRootNextPage: suspend (DocsBranch) -> DocsBranch,
    private val onFocusRequest: (String) -> Unit,
    private val newIdProvider: () -> String = ::newId,
    private val reloadRootPage: (suspend () -> DocsBranch)? = null,
    private val isOffline: () -> Boolean = { false },
) {
    private data class HandoffSource(
        val anchorText: String,
        val anchorCursor: Int,
        val targetId: String,
        val targetInitialText: String,
        val targetInitialCursor: Int,
    )

    private data class MoveRollback(
        val nodeId: String,
        val originalParentId: String,
        val originalNode: Node,
        val originalIndex: Int,
        val originalPrevId: String?,
        val originalNextId: String?,
        val originalHadChildren: Boolean,
        val destParentId: String,
        val indent: Boolean,
        val destHadChildrenBefore: Boolean,
        val destWasLoadedBefore: Boolean,
        // 動かした行が旧い親の最後の子だった時、空になった枝を展開ごと外す。
        // 失敗で戻す時に、この枝と展開状態を元に戻す。
        var oldBranchPruned: Boolean = false,
        var oldBranchExpansion: Expansion? = null,
    )

    var notice by mutableStateOf<String?>(null)
    var activeRowId by mutableStateOf<String?>(null)
        private set
    var pendingFocusId by mutableStateOf<String?>(null)
        private set
    var focusTick by mutableIntStateOf(0)
        private set

    private val opQueueLock = Any()
    private val pendingOps = ArrayDeque<suspend () -> Unit>()
    private var draining = false
    private val localDraftIds = mutableSetOf<String>()
    private val movingIds = mutableSetOf<String>()
    private val handoffs = mutableStateMapOf<String, HandoffSource>()

    private fun enqueueOp(block: suspend () -> Unit) {
        val shouldStart = synchronized(opQueueLock) {
            pendingOps.addLast(block)
            if (draining) false else {
                draining = true
                true
            }
        }
        if (shouldStart) {
            scope.launch { drainOps() }
        }
    }

    private suspend fun drainOps() {
        while (true) {
            val next = synchronized(opQueueLock) {
                if (pendingOps.isEmpty()) {
                    draining = false
                    null
                } else {
                    pendingOps.removeFirst()
                }
            } ?: return
            try {
                next()
            } catch (e: CancellationException) {
                synchronized(opQueueLock) {
                    draining = false
                    pendingOps.clear()
                }
                throw e
            }
        }
    }

    fun isLocalDraft(nodeId: String): Boolean =
        nodeId in localDraftIds || edits.existing(nodeId)?.isLocalDraft == true

    fun isUnsentDraft(node: Node): Boolean {
        if (node.id in localDraftIds || node.localQueued) return true
        val draft = edits.existing(node.id) ?: return false
        return draft.isLocalDraft || draft.createQueued || draft.base.localQueued
    }

    fun isRedirectingFrom(nodeId: String): Boolean =
        pendingFocusId != null && activeRowId != null && activeRowId != nodeId && nodeId in handoffs

    fun onRowFocused(nodeId: String) {
        if (pendingFocusId == nodeId) {
            pendingFocusId = null
            handoffs.clear()
            activeRowId = nodeId
            discardEmptyDraftsExcept(keepId = nodeId)
            return
        }
        if (pendingFocusId != null && nodeId in handoffs) {
            // Focus is still transferring from this source row to pendingFocusId.
            return
        }
        pendingFocusId = null
        handoffs.clear()
        activeRowId = nodeId
        discardEmptyDraftsExcept(keepId = nodeId)
    }

    fun onRowBlurred(nodeId: String) {
        if (activeRowId == nodeId && pendingFocusId == null) {
            activeRowId = null
        }
    }

    fun onLeave() {
        pendingFocusId = null
        handoffs.clear()
        activeRowId = null
        discardEmptyDraftsExcept(keepId = null)
    }

    fun forwardShadowText(fromNodeId: String, shadowText: String, offline: Boolean) {
        val src = handoffs[fromNodeId] ?: return
        val targetDraft = edits.existing(src.targetId) ?: return
        val typed = extractHandoffTyped(src.anchorText, src.anchorCursor, shadowText)
        val baseText = src.targetInitialText
        val baseCursor = src.targetInitialCursor.coerceIn(0, baseText.length)
        val newText = baseText.substring(0, baseCursor) + typed + baseText.substring(baseCursor)
        val newCursor = baseCursor + typed.length
        targetDraft.changeValue(TextFieldValue(newText, TextRange(newCursor)), offline || isOffline())
    }

    fun commitActiveCompositionAndEnter(fromNodeId: String, currentShadow: TextFieldValue?) {
        if (currentShadow != null) {
            forwardShadowText(fromNodeId, currentShadow.text, isOffline())
        }
        onEnterActive(fromNodeId = fromNodeId, currentShadow = currentShadow)
    }

    fun onEnterActive(fromNodeId: String? = null, currentShadow: TextFieldValue? = null) {
        val targetId = activeRowId ?: return
        val row = tree.rows(getRootPage()).firstOrNull { !it.footer && it.node.id == targetId } ?: return
        val draft = edits.existing(targetId) ?: edits.draft(row.node).also { bindDraft(it) }
        onEnter(row, draft, carryHandoffFrom = fromNodeId, carryShadowText = currentShadow?.text)
    }

    fun indentActive() {
        val targetId = activeRowId ?: return
        val row = tree.rows(getRootPage()).firstOrNull { !it.footer && it.node.id == targetId } ?: return
        val draft = edits.existing(targetId) ?: edits.draft(row.node).also { bindDraft(it) }
        indent(row, draft)
    }

    fun outdentActive() {
        val targetId = activeRowId ?: return
        val row = tree.rows(getRootPage()).firstOrNull { !it.footer && it.node.id == targetId } ?: return
        val draft = edits.existing(targetId) ?: edits.draft(row.node).also { bindDraft(it) }
        outdent(row, draft)
    }

    fun bindDraft(draft: InlineEdits.Draft) {
        if (draft.isLocalDraft) localDraftIds.add(draft.base.id)
        draft.onNodeUpdated = { updated -> replaceNodeInTree(updated) }
        draft.onFirstText = { d -> enqueueCreate(d) }
    }

    private fun rootId(): String? = getRootPage().parent?.id

    private fun branchFor(parentId: String): DocsBranch? =
        if (rootId() == parentId) getRootPage() else tree[parentId]?.page

    private fun updateBranch(parentId: String, transform: (DocsBranch) -> DocsBranch) {
        if (rootId() == parentId) {
            setRootPage(transform(getRootPage()))
        } else {
            tree.updateBranch(parentId, transform)
        }
    }

    private fun setBranchData(parentId: String, branch: DocsBranch) {
        if (rootId() == parentId) {
            setRootPage(branch)
        } else {
            tree.setBranch(parentId, branch)
        }
    }

    private fun allBranchIds(): List<String> = buildList {
        rootId()?.let { add(it) }
        addAll(tree.loadedBranchIds())
    }.distinct()

    private fun findBranchContaining(nodeId: String): Pair<String, DocsBranch>? {
        for (parentId in allBranchIds()) {
            val branch = branchFor(parentId) ?: continue
            if (branch.nodes.any { it.id == nodeId }) return parentId to branch
        }
        return null
    }

    /**
     * 子が0件になり続きのページも無くなった枝は、案内の代わりに展開ごと外す。
     * hasChildren からも外れるので、折りたたみの印も消える。
     * 本当に中身の無い枝を自分で展開した時の案内は、ここでは消さない。
     */
    private fun pruneBranchIfEmpty(parentId: String): Boolean {
        if (parentId == rootId()) return false
        val emptied = tree[parentId] ?: return false
        val page = emptied.page ?: return false
        if (page.nodes.isNotEmpty() || page.next != null) return false
        tree.removeBranch(parentId)
        findBranchContaining(parentId)?.let { (ownerId, _) ->
            updateBranch(ownerId) { branch ->
                if (parentId in branch.hasChildren) branch.copy(hasChildren = branch.hasChildren - parentId) else branch
            }
        }
        return true
    }

    private suspend fun ensureBranchLoaded(parentId: String): DocsBranch =
        if (rootId() == parentId) getRootPage() else tree.ensureLoaded(parentId)

    private suspend fun loadBranchNextPage(parentId: String): DocsBranch? {
        if (rootId() == parentId) {
            val current = getRootPage()
            if (current.next == null) return current
            val next = loadRootNextPage(current)
            setRootPage(next)
            return next
        }
        return tree.loadNextPage(parentId)
    }

    private suspend fun reloadBranchPreservingDrafts(parentId: String): DocsBranch? {
        val before = branchFor(parentId)
        val fresh = if (rootId() == parentId) {
            val loader = reloadRootPage ?: return before
            loader()
        } else {
            tree.reloadBranch(parentId)
        }
        val merged = mergePreservedDrafts(
            before = before,
            fresh = fresh,
            isDraft = ::isUnsentDraft,
            preservedParentIds = tree.parentsWithMatchingInSubtree(::isUnsentDraft),
        )
        setBranchData(parentId, merged)
        for (node in fresh.nodes) {
            val existing = edits.existing(node.id)
            if (existing != null && !existing.isLocalDraft && !existing.pending) {
                existing.base = node
            }
        }
        return merged
    }

    fun replaceNodeInTree(updated: Node) {
        val parentId = updated.parent
        if (parentId != null && branchFor(parentId)?.nodes?.any { it.id == updated.id } == true) {
            updateBranch(parentId) { branch ->
                branch.copy(nodes = branch.nodes.map { if (it.id == updated.id) updated else it })
            }
        } else {
            val actual = findBranchContaining(updated.id)
            if (actual != null) {
                val (actualParentId, _) = actual
                updateBranch(actualParentId) { branch ->
                    branch.copy(nodes = branch.nodes.map { existing ->
                        if (existing.id != updated.id) existing
                        else {
                            // Keep optimistic parent/sortOrder if the node moved in-tree while a write was in flight.
                            val patched = JSONObject(updated.raw.toString())
                                .put("parent_id", existing.parent ?: actualParentId)
                            existing.sortOrder?.let { patched.put("sort_order", it) }
                            Node(patched, localQueued = updated.localQueued)
                        }
                    })
                }
            }
        }
        tree.updateBranch(updated.id) { branch ->
            branch.copy(parent = updated)
        }
    }

    private fun requestFocusOn(nodeId: String) {
        activeRowId = nodeId
        pendingFocusId = nodeId
        focusTick++
        onFocusRequest(nodeId)
    }

    fun onEnter(
        row: OutlineRow,
        draft: InlineEdits.Draft,
        carryHandoffFrom: String? = null,
        carryShadowText: String? = null,
    ) {
        if (row.footer || row.node.typed) return
        if (!draft.isLocalDraft && !row.node.edit) return
        if (draft.isLocalDraft && !draft.createQueued && draft.value.isBlank()) return
        val ownerParent = row.owner.parent ?: return
        if (!ownerParent.add) return

        notice = null
        discardEmptyDraftsExcept(keepId = row.node.id)

        val owner = branchFor(ownerParent.id) ?: row.owner
        val idx = owner.nodes.indexOfFirst { it.id == row.node.id }
        if (idx < 0) return

        val plan = planEnterSplit(draft.value, draft.fieldValue.selection.start, draft.fieldValue.selection.end)
        if (plan.splitText) {
            draft.fieldValue = TextFieldValue(plan.left, TextRange(plan.left.length))
        }

        val insertIndex = if (plan.insertBefore) idx else idx + 1
        val sortPlan = planSortOrderForInsert(owner.nodes, insertIndex, hasMore = owner.next != null)
        val provisionalSortOrder: Double
        val needsResolution: Boolean
        when {
            sortPlan is SortOrderResult.Ready && sortPlan.siblingUpdates.isEmpty() -> {
                provisionalSortOrder = sortPlan.insertOrder
                needsResolution = false
            }
            else -> {
                val leftOrder = if (insertIndex > 0) owner.nodes[insertIndex - 1].sortOrder else null
                val rightOrder = if (insertIndex < owner.nodes.size) owner.nodes[insertIndex].sortOrder else null
                provisionalSortOrder = leftOrder ?: rightOrder?.minus(1.0) ?: 1.0
                needsResolution = true
            }
        }

        val newNodeId = newIdProvider()
        val initialText = if (plan.splitText) plan.right else ""
        val draftNode = syntheticDraftNode(newNodeId, ownerParent, provisionalSortOrder, initialText)
        val newDraft = edits.draftForNew(draftNode, initialText, cursorAtStart = plan.splitText)
        newDraft.needsSortOrderResolution = needsResolution
        bindDraft(newDraft)
        localDraftIds.add(newNodeId)

        updateBranch(ownerParent.id) { current ->
            val curIdx = current.nodes.indexOfFirst { it.id == row.node.id }
            val at = if (curIdx < 0) current.nodes.size else if (plan.insertBefore) curIdx else curIdx + 1
            val updatedNodes = current.nodes.toMutableList().apply { add(at, draftNode) }
            current.copy(nodes = updatedNodes)
        }

        val anchorText = draft.fieldValue.text
        val anchorCursor = draft.fieldValue.selection.end.coerceIn(0, anchorText.length)
        val targetInitCursor = if (plan.splitText) 0 else initialText.length
        handoffs[row.node.id] = HandoffSource(
            anchorText = anchorText,
            anchorCursor = anchorCursor,
            targetId = newNodeId,
            targetInitialText = initialText,
            targetInitialCursor = targetInitCursor,
        )
        if (carryHandoffFrom != null && carryHandoffFrom != row.node.id) {
            val prev = handoffs[carryHandoffFrom]
            val carriedText = carryShadowText ?: prev?.anchorText ?: ""
            handoffs[carryHandoffFrom] = HandoffSource(
                anchorText = carriedText,
                anchorCursor = carriedText.length,
                targetId = newNodeId,
                targetInitialText = initialText,
                targetInitialCursor = targetInitCursor,
            )
        }
        requestFocusOn(newNodeId)

        if (draft.isLocalDraft) {
            enqueueCreate(draft)
        } else if (draft.value != draft.base.title) {
            enqueueOp { draft.flushNow() }
        }
        if (plan.splitText && titleValid(initialText)) {
            enqueueCreate(newDraft)
        }
    }

    fun enqueueCreate(draft: InlineEdits.Draft) {
        if (!draft.isLocalDraft || draft.createQueued || !titleValid(draft.value)) return
        // Immediately reflect non-blank text in the tree node so blank=false and add=true
        // (allows indenting a subsequent row under this row before POST /nodes returns).
        val parentId = draft.base.parent
        val parent = parentId?.let { branchFor(it)?.parent }
        if (parent != null) {
            val nonBlank = syntheticDraftNode(
                draft.base.id,
                parent,
                draft.base.sortOrder ?: 1.0,
                draft.value,
            )
            draft.base = nonBlank
            replaceNodeInTree(nonBlank)
        }
        draft.createQueued = true
        enqueueOp {
            createDraftLocked(draft)
        }
    }

    private suspend fun resolveSortOrderForNode(
        parentId: String,
        nodeId: String,
        offline: Boolean,
    ): Double? {
        for (attempt in 0..1) {
            var branch = branchFor(parentId) ?: return null
            var pagesLoaded = 0
            while (true) {
                val nodeIdx = branch.nodes.indexOfFirst { it.id == nodeId }
                if (nodeIdx < 0) return null
                val siblings = branch.nodes.filterNot { it.id == nodeId }
                val insertIdx = nodeIdx.coerceIn(0, siblings.size)
                when (val result = planSortOrderForInsert(siblings, insertIdx, hasMore = branch.next != null)) {
                    is SortOrderResult.NeedsNextPage -> {
                        if (offline || pagesLoaded >= 10) {
                            notice = if (offline) {
                                "オフラインのため続きの段落を読み込めませんでした"
                            } else {
                                "続きの段落を読み込んでから操作してください"
                            }
                            return null
                        }
                        branch = try {
                            loadBranchNextPage(parentId) ?: break
                        } catch (e: CancellationException) {
                            throw e
                        } catch (_: Exception) {
                            notice = "続きの段落を読み込めませんでした"
                            return null
                        }
                        pagesLoaded++
                    }
                    is SortOrderResult.Impossible -> {
                        notice = "並び順を計算できませんでした。再読み込みしてください"
                        return null
                    }
                    is SortOrderResult.Ready -> {
                        if (result.siblingUpdates.isEmpty()) return result.insertOrder
                        var conflict = false
                        for ((sibling, newOrder) in result.siblingUpdates.asReversed()) {
                            if (sibling.id in localDraftIds) {
                                val updatedDraftNode = Node(
                                    JSONObject(sibling.raw.toString()).put("sort_order", newOrder),
                                    localQueued = sibling.localQueued,
                                )
                                edits.existing(sibling.id)?.base = updatedDraftNode
                                replaceNodeInTree(updatedDraftNode)
                                continue
                            }
                            if (!sibling.edit) {
                                notice = "並び順を変更できない行があるため挿入できませんでした"
                                return null
                            }
                            try {
                                val patch = JSONObject().put("sort_order", newOrder)
                                var patchedNode: Node? = null
                                val useOffline = offline || sibling.localQueued
                                val sent = client.commit(
                                    Mutation("update", sibling.id, patch, sibling.updated),
                                    useOffline,
                                ) { serverNode ->
                                    patchedNode = mergeNode(serverNode, previous = sibling)
                                }
                                val updatedSibling = if (sent) {
                                    requireNotNull(patchedNode)
                                } else {
                                    Node(
                                        JSONObject(sibling.raw.toString()).put("sort_order", newOrder),
                                        localQueued = sibling.localQueued,
                                    )
                                }
                                edits.existing(sibling.id)?.let { d ->
                                    d.base = updatedSibling
                                    if (!sent) d.queued = true
                                }
                                replaceNodeInTree(updatedSibling)
                            } catch (e: CancellationException) {
                                throw e
                            } catch (e: RequestError) {
                                if (e.status in setOf(409, 412) && attempt == 0 && !offline) {
                                    conflict = true
                                    break
                                }
                                notice = "並び順を更新できませんでした。再読み込みしてください"
                                return null
                            } catch (_: Exception) {
                                notice = "並び順を更新できませんでした"
                                return null
                            }
                        }
                        if (conflict) {
                            try {
                                reloadBranchPreservingDrafts(parentId)
                            } catch (e: CancellationException) {
                                throw e
                            } catch (_: Exception) {
                                notice = "最新の並び順を読み込めませんでした"
                                return null
                            }
                            break
                        }
                        return result.insertOrder
                    }
                }
            }
        }
        notice = "並び順の更新が競合しました。再読み込みしてください"
        return null
    }

    private suspend fun createDraftLocked(draft: InlineEdits.Draft): Boolean {
        if (!draft.isLocalDraft) return true
        val parentId = draft.base.parent ?: run {
            draft.createQueued = false
            return false
        }
        val owner = branchFor(parentId) ?: run {
            draft.createQueued = false
            return false
        }
        if (owner.nodes.none { it.id == draft.base.id }) {
            draft.createQueued = false
            return false
        }
        val parent = owner.parent ?: run {
            draft.createQueued = false
            return false
        }
        val title = draft.value
        if (!titleValid(title)) {
            draft.createQueued = false
            return false
        }
        val offline = owner.offline || isOffline()
        val sortOrder = if (draft.needsSortOrderResolution) {
            val resolved = resolveSortOrderForNode(parentId, draft.base.id, offline)
            if (resolved == null) {
                draft.createQueued = false
                draft.problem = notice ?: "並び順を確定できませんでした"
                return false
            }
            draft.base = syntheticDraftNode(draft.base.id, parent, resolved, title)
            draft.needsSortOrderResolution = false
            replaceNodeInTree(draft.base)
            resolved
        } else {
            draft.base.sortOrder
        }
        return try {
            var created: Node? = null
            val payload = newData(draft.base.id, parent, "paragraph", title, "", "", sortOrder)
            val sent = client.commit(Mutation("create", draft.base.id, payload, null), offline) { result ->
                created = mergeNode(result, fallbackPermission = parent.raw.str("permission").ifBlank { "write" })
            }
            val finalNode = if (sent) {
                requireNotNull(created)
            } else {
                draft.queued = true
                Node(
                    JSONObject(payload.toString())
                        .put("permission", parent.raw.str("permission").ifBlank { "write" })
                        .put("docs_library_id", parent.library)
                        .put("updated_at", ""),
                    localQueued = true,
                )
            }
            draft.base = finalNode
            draft.isLocalDraft = false
            draft.createQueued = false
            draft.problem = null
            localDraftIds.remove(finalNode.id)
            replaceNodeInTree(finalNode)
            if (draft.value != finalNode.title) {
                draft.flushNow()
            }
            true
        } catch (e: CancellationException) {
            throw e
        } catch (_: Exception) {
            draft.createQueued = false
            draft.problem = "保存できませんでした。下書きを保持しています"
            false
        }
    }

    private fun discardDraftNode(nodeId: String) {
        val draft = edits.existing(nodeId)
        val declaredParent = draft?.base?.parent
        val emptiedParents = mutableSetOf<String>()
        if (declaredParent != null) {
            emptiedParents.add(declaredParent)
            updateBranch(declaredParent) { current ->
                current.copy(nodes = current.nodes.filterNot { it.id == nodeId })
            }
        }
        for (parentId in allBranchIds()) {
            if (parentId == declaredParent) continue
            val branch = branchFor(parentId) ?: continue
            if (branch.nodes.none { it.id == nodeId }) continue
            emptiedParents.add(parentId)
            updateBranch(parentId) { current ->
                current.copy(nodes = current.nodes.filterNot { it.id == nodeId })
            }
        }
        // 空の下書き行を消して親の子が0件になった時も、その枝を展開ごと外す。
        for (parentId in emptiedParents) pruneBranchIfEmpty(parentId)
        localDraftIds.remove(nodeId)
        handoffs.remove(nodeId)
        if (activeRowId == nodeId) activeRowId = null
        if (pendingFocusId == nodeId) pendingFocusId = null
        edits.discard(nodeId)
    }

    fun discardIfEmpty(nodeId: String) {
        if (nodeId in movingIds) return
        val draft = edits.existing(nodeId) ?: return
        if (!draft.isLocalDraft || draft.createQueued || draft.value.isNotBlank()) return
        discardDraftNode(nodeId)
    }

    fun discardEmptyDraftsExcept(keepId: String? = null) {
        val toRemove = localDraftIds.toList().filter { id ->
            if (id == keepId || id in movingIds) return@filter false
            val draft = edits.existing(id)
            draft == null || (draft.isLocalDraft && !draft.createQueued && draft.value.isBlank())
        }
        for (id in toRemove) {
            discardDraftNode(id)
        }
    }

    private fun emptyBranchFor(oldOwner: DocsBranch, newParent: Node): DocsBranch = DocsBranch(
        parent = newParent,
        nodes = emptyList(),
        ancestors = oldOwner.ancestors + listOfNotNull(oldOwner.parent?.raw),
        hasChildren = emptySet(),
        next = null,
        createRoot = false,
        offline = oldOwner.offline,
        tags = emptyList(),
    )

    private fun resolveLocalIndentDest(oldOwner: DocsBranch, prevSibling: Node): DocsBranch? {
        val existing = tree[prevSibling.id]?.page
        if (existing != null) {
            return if (existing.next == null) existing else null
        }
        if (prevSibling.id !in oldOwner.hasChildren) {
            return emptyBranchFor(oldOwner, prevSibling)
        }
        return null
    }

    private fun applyOptimisticMove(
        nodeId: String,
        draft: InlineEdits.Draft,
        oldOwner: DocsBranch,
        oldParent: Node,
        newParent: Node,
        destBranch: DocsBranch,
        insertIndex: Int,
        indent: Boolean,
        provisionalOrder: Double,
        needsResolution: Boolean,
    ): MoveRollback {
        val oldIdx = oldOwner.nodes.indexOfFirst { it.id == nodeId }
        val originalNode = oldOwner.nodes.getOrNull(oldIdx) ?: draft.base
        val rollback = MoveRollback(
            nodeId = nodeId,
            originalParentId = oldParent.id,
            originalNode = originalNode,
            originalIndex = oldIdx.coerceAtLeast(0),
            originalPrevId = oldOwner.nodes.getOrNull(oldIdx - 1)?.id,
            originalNextId = oldOwner.nodes.getOrNull(oldIdx + 1)?.id,
            originalHadChildren = nodeId in oldOwner.hasChildren,
            destParentId = newParent.id,
            indent = indent,
            destHadChildrenBefore = newParent.id in oldOwner.hasChildren,
            destWasLoadedBefore = tree[newParent.id] != null,
        )
        val movingNode = if (draft.isLocalDraft) {
            syntheticDraftNode(nodeId, newParent, provisionalOrder, draft.value)
        } else {
            Node(
                JSONObject(originalNode.raw.toString())
                    .put("parent_id", newParent.id)
                    .put("sort_order", provisionalOrder),
                localQueued = originalNode.localQueued,
            )
        }

        updateBranch(oldParent.id) { current ->
            val remaining = current.nodes.filterNot { it.id == nodeId }
            val nextHas = current.hasChildren.toMutableSet().apply {
                remove(nodeId)
                if (indent) add(newParent.id)
            }
            current.copy(nodes = remaining, hasChildren = nextHas)
        }

        val currentDest = branchFor(newParent.id) ?: destBranch
        val destParentPreserved = if (currentDest.parent?.id == newParent.id && !currentDest.parent.add && newParent.add) {
            newParent
        } else {
            currentDest.parent ?: newParent
        }
        val destNodesUpdated = currentDest.nodes.filterNot { it.id == nodeId }.toMutableList().apply {
            add(insertIndex.coerceIn(0, size), movingNode)
        }
        val destHasUpdated = currentDest.hasChildren.toMutableSet().apply {
            if (rollback.originalHadChildren) add(nodeId)
            if (!indent) {
                val oldAfter = branchFor(oldParent.id)
                if (oldAfter != null && oldAfter.nodes.isEmpty() && oldAfter.next == null) {
                    remove(oldParent.id)
                }
            }
        }
        setBranchData(
            newParent.id,
            currentDest.copy(parent = destParentPreserved, nodes = destNodesUpdated, hasChildren = destHasUpdated),
        )
        // 画面上で先に動かした時点で旧い親の子が0件になり、続きも無いなら枝を外す。
        val emptiedBefore = tree[oldParent.id]
        if (pruneBranchIfEmpty(oldParent.id)) {
            rollback.oldBranchPruned = true
            rollback.oldBranchExpansion = emptiedBefore
        }
        if (draft.isLocalDraft) {
            draft.base = movingNode
            if (needsResolution) draft.needsSortOrderResolution = true
        }
        return rollback
    }

    private fun rollbackMovedRow(rollback: MoveRollback, draft: InlineEdits.Draft) {
        if (rollback.oldBranchPruned) {
            // 外した枝と展開状態を戻してから、行を元の位置に戻す。
            rollback.oldBranchExpansion?.let { emptied ->
                tree.restoreBranch(rollback.originalParentId, emptied.copy(loading = false))
            }
            findBranchContaining(rollback.originalParentId)?.let { (ownerId, _) ->
                updateBranch(ownerId) { branch ->
                    if (rollback.originalParentId in branch.hasChildren) branch
                    else branch.copy(hasChildren = branch.hasChildren + rollback.originalParentId)
                }
            }
        }
        updateBranch(rollback.destParentId) { current ->
            val remaining = current.nodes.filterNot { it.id == rollback.nodeId }
            val nextHas = current.hasChildren.toMutableSet().apply {
                remove(rollback.nodeId)
                if (!rollback.indent) add(rollback.originalParentId)
            }
            current.copy(nodes = remaining, hasChildren = nextHas)
        }
        if (rollback.indent && !rollback.destWasLoadedBefore) {
            val destAfter = branchFor(rollback.destParentId)
            if (destAfter != null && destAfter.nodes.isEmpty() && destAfter.next == null) {
                tree.removeBranch(rollback.destParentId)
            }
        }
        updateBranch(rollback.originalParentId) { current ->
            val without = current.nodes.filterNot { it.id == rollback.nodeId }.toMutableList()
            val insertAt = when {
                rollback.originalPrevId != null && without.any { it.id == rollback.originalPrevId } ->
                    without.indexOfFirst { it.id == rollback.originalPrevId } + 1
                rollback.originalNextId != null && without.any { it.id == rollback.originalNextId } ->
                    without.indexOfFirst { it.id == rollback.originalNextId }
                else -> rollback.originalIndex.coerceIn(0, without.size)
            }
            without.add(insertAt.coerceIn(0, without.size), rollback.originalNode)
            val nextHas = current.hasChildren.toMutableSet().apply {
                if (rollback.originalHadChildren) add(rollback.nodeId)
                if (rollback.indent && !rollback.destHadChildrenBefore) {
                    val destAfter = branchFor(rollback.destParentId)
                    if (destAfter == null || (destAfter.nodes.isEmpty() && destAfter.next == null)) {
                        remove(rollback.destParentId)
                    }
                }
            }
            current.copy(nodes = without, hasChildren = nextHas)
        }
        draft.base = rollback.originalNode
    }

    fun indent(row: OutlineRow, draft: InlineEdits.Draft) {
        if (!canIndentRow(row, draft.isLocalDraft)) return
        notice = null
        val nodeId = row.node.id
        val oldOwner = branchFor(row.owner.parent?.id ?: return) ?: row.owner
        val oldParent = oldOwner.parent ?: return
        val freshRow = row.copy(owner = oldOwner)
        if (!canIndentRow(freshRow, draft.isLocalDraft)) return
        val prevSibling = findIndentPreviousSibling(freshRow) ?: return

        val localDest = resolveLocalIndentDest(oldOwner, prevSibling)
        if (localDest != null) {
            val destNodes = localDest.nodes.filterNot { it.id == nodeId }
            val sortPlan = planSortOrderForInsert(destNodes, destNodes.size, hasMore = false)
            val provisionalOrder = if (sortPlan is SortOrderResult.Ready && sortPlan.siblingUpdates.isEmpty()) {
                sortPlan.insertOrder
            } else {
                destNodes.lastOrNull()?.sortOrder?.plus(1.0) ?: 1.0
            }
            val needsResolution = sortPlan !is SortOrderResult.Ready || sortPlan.siblingUpdates.isNotEmpty()
            movingIds.add(nodeId)
            val rollback = applyOptimisticMove(
                nodeId = nodeId,
                draft = draft,
                oldOwner = oldOwner,
                oldParent = oldParent,
                newParent = prevSibling,
                destBranch = localDest,
                insertIndex = destNodes.size,
                indent = true,
                provisionalOrder = provisionalOrder,
                needsResolution = needsResolution,
            )
            if (draft.isLocalDraft && !draft.createQueued) {
                movingIds.remove(nodeId)
                requestFocusOn(nodeId)
                return
            }
            enqueueOp {
                try {
                    commitMoveLocked(nodeId, draft, prevSibling.id, rollback, needsResolution)
                } finally {
                    movingIds.remove(nodeId)
                }
            }
            return
        }

        // Destination has children not yet loaded in memory -> load from cache/server on FIFO queue.
        movingIds.add(nodeId)
        enqueueOp {
            try {
                loadAndMoveLocked(nodeId, draft, indent = true)
            } finally {
                movingIds.remove(nodeId)
            }
        }
    }

    fun outdent(row: OutlineRow, draft: InlineEdits.Draft) {
        val currentRows = tree.rows(getRootPage())
        if (!canOutdentRow(row, currentRows, rootId(), draft.isLocalDraft)) return
        notice = null
        val nodeId = row.node.id
        val freshRow = currentRows.firstOrNull { !it.footer && it.node.id == nodeId } ?: return
        val oldOwner = freshRow.owner
        val oldParent = oldOwner.parent ?: return
        val (grandOwner0, _) = findOutdentTarget(freshRow, currentRows, rootId()) ?: return
        val grandParent = grandOwner0.parent ?: return
        val grandOwner = branchFor(grandParent.id) ?: grandOwner0
        val parentIdx = grandOwner.nodes.indexOfFirst { it.id == oldParent.id }
        if (parentIdx < 0) return

        val needsNextPage = parentIdx + 1 == grandOwner.nodes.size && grandOwner.next != null
        if (!needsNextPage) {
            val destNodes = grandOwner.nodes.filterNot { it.id == nodeId }
            val insertIdx = (destNodes.indexOfFirst { it.id == oldParent.id } + 1).coerceIn(0, destNodes.size)
            val sortPlan = planSortOrderForInsert(destNodes, insertIdx, hasMore = grandOwner.next != null)
            val provisionalOrder = if (sortPlan is SortOrderResult.Ready && sortPlan.siblingUpdates.isEmpty()) {
                sortPlan.insertOrder
            } else {
                destNodes.getOrNull(insertIdx - 1)?.sortOrder ?: 1.0
            }
            val needsResolution = sortPlan !is SortOrderResult.Ready || sortPlan.siblingUpdates.isNotEmpty()
            movingIds.add(nodeId)
            val rollback = applyOptimisticMove(
                nodeId = nodeId,
                draft = draft,
                oldOwner = oldOwner,
                oldParent = oldParent,
                newParent = grandParent,
                destBranch = grandOwner,
                insertIndex = insertIdx,
                indent = false,
                provisionalOrder = provisionalOrder,
                needsResolution = needsResolution,
            )
            if (draft.isLocalDraft && !draft.createQueued) {
                movingIds.remove(nodeId)
                requestFocusOn(nodeId)
                return
            }
            enqueueOp {
                try {
                    commitMoveLocked(nodeId, draft, grandParent.id, rollback, needsResolution)
                } finally {
                    movingIds.remove(nodeId)
                }
            }
            return
        }

        movingIds.add(nodeId)
        enqueueOp {
            try {
                loadAndMoveLocked(nodeId, draft, indent = false)
            } finally {
                movingIds.remove(nodeId)
            }
        }
    }

    private suspend fun loadAndMoveLocked(nodeId: String, draft: InlineEdits.Draft, indent: Boolean) {
        if (draft.isLocalDraft && (draft.createQueued || titleValid(draft.value))) {
            val created = createDraftLocked(draft)
            if (!created) {
                notice = "保存できなかったため移動を中止しました"
                return
            }
        }
        if (!draft.isLocalDraft) {
            val flushed = draft.flushNow()
            if (!flushed) {
                notice = "保存できなかったため移動を中止しました"
                return
            }
        }

        val currentRows = tree.rows(getRootPage())
        val row = currentRows.firstOrNull { !it.footer && it.node.id == nodeId } ?: return
        val oldOwner = row.owner
        val oldParent = oldOwner.parent ?: return
        val offline = oldOwner.offline || isOffline()

        val newParent: Node
        val destBranch: DocsBranch
        val insertIndex: Int

        if (indent) {
            if (!canIndentRow(row, draft.isLocalDraft)) return
            val prevSibling = findIndentPreviousSibling(row) ?: return
            newParent = prevSibling
            val localDest = resolveLocalIndentDest(oldOwner, prevSibling)
            var loaded = localDest ?: try {
                val fetched = ensureBranchLoaded(prevSibling.id)
                if (fetched.parent?.id == prevSibling.id && !fetched.parent.add && prevSibling.add) {
                    val fixed = fetched.copy(parent = prevSibling)
                    setBranchData(prevSibling.id, fixed)
                    fixed
                } else {
                    fetched
                }
            } catch (e: CancellationException) {
                throw e
            } catch (_: Exception) {
                notice = if (offline) {
                    "オフラインのため移動先の子を確認できず、1段下げられません"
                } else {
                    "移動先を読み込めませんでした"
                }
                return
            }
            var pages = 0
            while (loaded.next != null && pages < 10) {
                if (offline) {
                    notice = "オフラインのため移動先の末尾を確認できず、1段下げられません"
                    return
                }
                loaded = try {
                    loadBranchNextPage(prevSibling.id) ?: break
                } catch (e: CancellationException) {
                    throw e
                } catch (_: Exception) {
                    notice = "移動先の続きを読み込めませんでした"
                    return
                }
                pages++
            }
            if (loaded.next != null) {
                notice = "続きの段落を読み込んでから移動してください"
                return
            }
            destBranch = loaded
            insertIndex = destBranch.nodes.filterNot { it.id == nodeId }.size
        } else {
            if (!canOutdentRow(row, currentRows, rootId(), draft.isLocalDraft)) return
            val (grandOwner0, _) = findOutdentTarget(row, currentRows, rootId()) ?: return
            val grandParent = grandOwner0.parent ?: return
            newParent = grandParent
            var grandOwner = branchFor(grandParent.id) ?: grandOwner0
            val parentIdx = grandOwner.nodes.indexOfFirst { it.id == oldParent.id }
            if (parentIdx < 0) return
            if (parentIdx + 1 == grandOwner.nodes.size && grandOwner.next != null) {
                if (offline) {
                    notice = "オフラインのため続きの段落を読み込めませんでした"
                    return
                }
                grandOwner = try {
                    loadBranchNextPage(grandParent.id) ?: grandOwner
                } catch (e: CancellationException) {
                    throw e
                } catch (_: Exception) {
                    notice = "続きの段落を読み込めませんでした"
                    return
                }
            }
            destBranch = grandOwner
            val destNodes = destBranch.nodes.filterNot { it.id == nodeId }
            insertIndex = (destNodes.indexOfFirst { it.id == oldParent.id } + 1).coerceIn(0, destNodes.size)
        }

        val destNodes = destBranch.nodes.filterNot { it.id == nodeId }
        val sortPlan = planSortOrderForInsert(destNodes, insertIndex, hasMore = destBranch.next != null)
        val provisionalOrder = if (sortPlan is SortOrderResult.Ready && sortPlan.siblingUpdates.isEmpty()) {
            sortPlan.insertOrder
        } else {
            destNodes.getOrNull(insertIndex - 1)?.sortOrder ?: 1.0
        }
        val needsResolution = sortPlan !is SortOrderResult.Ready || sortPlan.siblingUpdates.isNotEmpty()
        val rollback = applyOptimisticMove(
            nodeId = nodeId,
            draft = draft,
            oldOwner = oldOwner,
            oldParent = oldParent,
            newParent = newParent,
            destBranch = destBranch,
            insertIndex = insertIndex,
            indent = indent,
            provisionalOrder = provisionalOrder,
            needsResolution = needsResolution,
        )
        if (draft.isLocalDraft && !draft.createQueued) {
            requestFocusOn(nodeId)
            return
        }
        commitMoveLocked(nodeId, draft, newParent.id, rollback, needsResolution)
    }

    private suspend fun commitMoveLocked(
        nodeId: String,
        draft: InlineEdits.Draft,
        targetParentId: String,
        rollback: MoveRollback,
        needsResolution: Boolean,
    ) {
        if (draft.isLocalDraft && (draft.createQueued || titleValid(draft.value))) {
            val created = createDraftLocked(draft)
            if (!created) {
                rollbackMovedRow(rollback, draft)
                notice = "保存できなかったため移動を中止しました"
                requestFocusOn(nodeId)
                return
            }
        }
        if (draft.isLocalDraft) {
            requestFocusOn(nodeId)
            return
        }
        if (draft.base.parent == targetParentId && !needsResolution) {
            // Created directly at targetParentId during createDraftLocked.
            requestFocusOn(nodeId)
            return
        }
        val flushed = draft.flushNow()
        if (!flushed) {
            rollbackMovedRow(rollback, draft)
            notice = "保存できなかったため移動を中止しました"
            requestFocusOn(nodeId)
            return
        }

        val destBranch = branchFor(targetParentId)
        // 枝を外した後は、外す前に持っていた内容から offline 等を引き継ぐ。
        val oldBranch = branchFor(rollback.originalParentId) ?: rollback.oldBranchExpansion?.page
        val offline = (oldBranch?.offline == true) || (destBranch?.offline == true) || isOffline() || draft.base.localQueued

        val resolvedOrder = if (needsResolution) {
            resolveSortOrderForNode(targetParentId, nodeId, offline)
        } else {
            destBranch?.nodes?.firstOrNull { it.id == nodeId }?.sortOrder
                ?: resolveSortOrderForNode(targetParentId, nodeId, offline)
        }
        if (resolvedOrder == null) {
            rollbackMovedRow(rollback, draft)
            if (notice == null) notice = "並び順を計算できませんでした。再読み込みしてください"
            requestFocusOn(nodeId)
            return
        }

        val movingNode = Node(
            JSONObject(draft.base.raw.toString())
                .put("parent_id", targetParentId)
                .put("sort_order", resolvedOrder),
            localQueued = draft.base.localQueued,
        )

        for (attempt in 0..1) {
            try {
                var movedResult: Node? = null
                val payload = JSONObject()
                    .put("new_parent_id", targetParentId)
                    .put("sort_order", resolvedOrder)
                    .put("leave_reference", false)
                val sent = client.commit(Mutation("move", nodeId, payload, draft.base.updated), offline) { result ->
                    movedResult = mergeNode(result, previous = draft.base)
                }
                val finalNode = if (sent) requireNotNull(movedResult) else {
                    draft.queued = true
                    movingNode
                }
                draft.base = finalNode
                replaceNodeInTree(finalNode)
                if (rollback.originalParentId != targetParentId) {
                    updateBranch(rollback.originalParentId) { branch ->
                        if (branch.nodes.none { it.id == nodeId }) branch
                        else branch.copy(nodes = branch.nodes.filterNot { it.id == nodeId })
                    }
                }
                // 競合の再読み込みで枝が戻っていた時も、成功後に空になっていたら外す。
                pruneBranchIfEmpty(rollback.originalParentId)
                notice = null
                requestFocusOn(nodeId)
                return
            } catch (e: CancellationException) {
                throw e
            } catch (e: RequestError) {
                if (e.status in setOf(409, 412) && attempt == 0 && !offline) {
                    val refreshed = try {
                        reloadBranchPreservingDrafts(rollback.originalParentId)
                    } catch (c: CancellationException) {
                        throw c
                    } catch (_: Exception) {
                        null
                    }
                    val freshNode = refreshed?.nodes?.firstOrNull { it.id == nodeId }
                    if (freshNode != null) {
                        draft.base = freshNode
                        continue
                    }
                }
                rollbackMovedRow(rollback, draft)
                notice = "移動できませんでした。元の位置に戻しました"
                requestFocusOn(nodeId)
                return
            } catch (_: Exception) {
                rollbackMovedRow(rollback, draft)
                notice = "移動できませんでした。元の位置に戻しました"
                requestFocusOn(nodeId)
                return
            }
        }
    }
}
