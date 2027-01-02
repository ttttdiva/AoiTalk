package com.aoitalk.mobile.docs

import androidx.compose.runtime.mutableStateMapOf
import com.aoitalk.mobile.IdentityError
import com.aoitalk.mobile.RequestError
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Job
import kotlinx.coroutines.launch

internal data class Expansion(
    val page: DocsBranch? = null,
    val loading: Boolean = false,
    val failed: Boolean = false,
)

internal data class OutlineRow(val owner: DocsBranch, val node: Node, val depth: Int, val footer: Boolean = false)

/**
 * 再取得した [fresh] に、未送信のローカル下書き（[isDraft] が真の行）を元の相対位置で引き継ぐ。
 * サーバー側へ既に反映されて [fresh] に同じ ID が含まれている場合は二重に追加しない。
 * [preservedParentIds] に含まれる親ノードは、配下に未送信の下書きが残るため hasChildren を維持する。
 */
internal fun mergePreservedDrafts(
    before: DocsBranch?,
    fresh: DocsBranch,
    isDraft: (Node) -> Boolean,
    preservedParentIds: Set<String> = emptySet(),
): DocsBranch {
    if (before == null) return fresh
    val mergedNodes = fresh.nodes.toMutableList()
    val freshIds = mergedNodes.mapTo(mutableSetOf()) { it.id }
    var changed = false
    for ((index, node) in before.nodes.withIndex()) {
        if (isDraft(node) && node.id !in freshIds) {
            var insertAt: Int? = null
            for (prevIdx in (index - 1) downTo 0) {
                val found = mergedNodes.indexOfFirst { it.id == before.nodes[prevIdx].id }
                if (found >= 0) {
                    insertAt = found + 1
                    break
                }
            }
            if (insertAt == null) {
                for (nextIdx in (index + 1) until before.nodes.size) {
                    val found = mergedNodes.indexOfFirst { it.id == before.nodes[nextIdx].id }
                    if (found >= 0) {
                        insertAt = found
                        break
                    }
                }
            }
            val at = (insertAt ?: index).coerceIn(0, mergedNodes.size)
            mergedNodes.add(at, node)
            freshIds.add(node.id)
            changed = true
        }
    }
    val extraHasChildren = if (preservedParentIds.isEmpty()) emptySet() else {
        preservedParentIds.filterTo(mutableSetOf()) { it in freshIds && it !in fresh.hasChildren }
    }
    if (!changed && extraHasChildren.isEmpty()) return fresh
    return fresh.copy(
        nodes = mergedNodes,
        hasChildren = if (extraHasChildren.isEmpty()) fresh.hasChildren else fresh.hasChildren + extraHasChildren,
    )
}

// Owned by the document, never by a recycled LazyColumn item.
internal class DocTree(
    private val scope: CoroutineScope,
    private val browse: suspend (String, String?) -> DocsBranch,
) {
    private val branches = mutableStateMapOf<String, Expansion>()
    private val requests = mutableMapOf<String, Job>()

    operator fun get(id: String) = branches[id]

    fun setBranch(id: String, branch: DocsBranch) {
        requests.remove(id)?.cancel()
        branches[id] = Expansion(branch)
    }

    fun updateBranch(id: String, transform: (DocsBranch) -> DocsBranch) {
        val current = branches[id] ?: return
        val page = current.page ?: return
        branches[id] = current.copy(page = transform(page))
    }

    fun loadedBranchIds(): List<String> = branches.keys.toList()

    fun removeBranch(id: String) {
        requests.remove(id)?.cancel()
        branches.remove(id)
    }

    /** 失敗した移動を元に戻す時などに、外した枝と展開状態をそのまま戻す。 */
    fun restoreBranch(id: String, expansion: Expansion) {
        requests.remove(id)?.cancel()
        branches[id] = expansion
    }

    /**
     * 画面が破棄される前に、展開中の行と読み込み済みの枝をまとめて保存する。
     * まだ中身の無い読み込み中の枝は、復元すると「読み込み中…」で止まるので外す。
     */
    fun snapshot(): Map<String, Expansion> = buildMap {
        for ((id, expansion) in branches) {
            if (expansion.page == null && !expansion.failed) continue
            put(id, if (expansion.loading) expansion.copy(loading = false) else expansion)
        }
    }

    /** 同じ画面に戻った時に、位置より先に展開と枝を復元する。 */
    fun restore(saved: Map<String, Expansion>) {
        for ((id, expansion) in saved) {
            if (id in branches) continue
            branches[id] = expansion
        }
    }

    fun hasAnyMatchingInSubtree(rootId: String, predicate: (Node) -> Boolean): Boolean {
        val visited = mutableSetOf<String>()
        val stack = ArrayDeque<String>()
        stack.add(rootId)
        while (stack.isNotEmpty()) {
            val id = stack.removeLast()
            if (!visited.add(id)) continue
            val page = branches[id]?.page ?: continue
            for (child in page.nodes) {
                if (predicate(child)) return true
                if (child.id in branches) stack.add(child.id)
            }
        }
        return false
    }

    fun parentsWithMatchingInSubtree(predicate: (Node) -> Boolean): Set<String> {
        if (branches.isEmpty()) return emptySet()
        return branches.keys.filterTo(mutableSetOf()) { hasAnyMatchingInSubtree(it, predicate) }
    }

    /**
     * 開いたページ本体が読み直された時、展開中の枝も同じタイミングで読み直す。
     * 読み込み中も既存の行を保ってスクロール位置が先頭へ戻るのを防ぎ、
     * 41件以上読み込み済みの枝はその件数まで続きも読み直して位置と子孫の展開を保つ。
     * 未送信の下書きは消さず、消えた親や子が0件になった親の枝は外す。
     */
    suspend fun refreshExpanded(
        root: DocsBranch,
        serverHasChildren: Set<String> = root.hasChildren,
        isDraft: (Node) -> Boolean = { false },
    ) {
        if (branches.isEmpty()) return
        val visited = mutableSetOf<String>()
        val queue = ArrayDeque<Pair<DocsBranch, Set<String>>>()
        queue.add(root to serverHasChildren)
        while (queue.isNotEmpty()) {
            val (parent, parentServerHasChildren) = queue.removeFirst()
            for (node in parent.nodes) {
                val id = node.id
                if (id !in branches || !visited.add(id)) continue
                val existing = branches[id] ?: continue
                if (isDraft(node) || id !in parentServerHasChildren) {
                    // 未送信の下書き親やサーバー上に子を持たない親は browse せず、配下の下書きだけ維持する。
                    if (hasAnyMatchingInSubtree(id, isDraft)) {
                        val existingPage = existing.page
                        if (existingPage != null) {
                            val keptNodes = existingPage.nodes.filter {
                                isDraft(it) || hasAnyMatchingInSubtree(it.id, isDraft)
                            }
                            val keptIds = keptNodes.mapTo(mutableSetOf()) { it.id }
                            val keptHasChildren = keptNodes.mapNotNull { child ->
                                if (child.id in keptIds && hasAnyMatchingInSubtree(child.id, isDraft)) child.id else null
                            }.toSet()
                            val kept = existingPage.copy(
                                parent = node,
                                nodes = keptNodes,
                                hasChildren = keptHasChildren,
                                next = null,
                                offline = parent.offline,
                            )
                            branches[id] = Expansion(kept)
                            queue.add(kept to emptySet())
                        }
                    } else {
                        collapse(id)
                    }
                    continue
                }
                try {
                    val targetCount = existing.page?.nodes?.count { !isDraft(it) } ?: 0
                    var fresh = browse(id, null)
                    while (fresh.nodes.size < targetCount) {
                        if (branches[id] !== existing) break
                        val cursor = fresh.next ?: break
                        val more = fresh.append(browse(id, cursor))
                        if (more.nodes.size <= fresh.nodes.size) break
                        fresh = more
                    }
                    if (branches[id] !== existing) {
                        branches[id]?.page?.let { queue.add(it to it.hasChildren) }
                        continue
                    }
                    val freshServerHasChildren = fresh.hasChildren
                    val preservedParents = parentsWithMatchingInSubtree(isDraft)
                    val merged = mergePreservedDrafts(
                        before = existing.page,
                        fresh = fresh,
                        isDraft = isDraft,
                        preservedParentIds = preservedParents,
                    )
                    if (merged.nodes.isEmpty() && merged.next == null) {
                        collapse(id)
                    } else {
                        branches[id] = Expansion(merged)
                        queue.add(merged to freshServerHasChildren)
                    }
                } catch (cancelled: CancellationException) {
                    throw cancelled
                } catch (error: Exception) {
                    if (branches[id] !== existing) {
                        branches[id]?.page?.let { queue.add(it to it.hasChildren) }
                        continue
                    }
                    if (error is IdentityError || error is RequestError && error.status in listOf(401, 403, 404)) {
                        collapse(id)
                        branches[id] = Expansion(failed = true)
                    } else {
                        branches[id] = Expansion(existing.page, failed = true)
                        existing.page?.let { queue.add(it to it.hasChildren) }
                    }
                }
            }
        }
        val orphaned = branches.keys.filter { it !in visited }
        for (id in orphaned) {
            requests.remove(id)?.cancel()
            branches.remove(id)
        }
    }

    suspend fun reloadBranch(id: String): DocsBranch {
        val loaded = browse(id, null)
        setBranch(id, loaded)
        return loaded
    }

    suspend fun ensureLoaded(id: String): DocsBranch {
        val existing = branches[id]?.page
        if (existing != null) return existing
        val loaded = browse(id, null)
        setBranch(id, loaded)
        return loaded
    }

    suspend fun loadNextPage(id: String): DocsBranch? {
        val current = branches[id]?.page ?: return null
        val cursor = current.next ?: return current
        val more = browse(id, cursor)
        val merged = current.append(more)
        setBranch(id, merged)
        return merged
    }

    fun toggle(id: String) {
        if (id in branches) collapse(id) else load(id)
    }

    private fun collapse(id: String) {
        val pending = ArrayDeque<String>()
        pending.add(id)
        while (pending.isNotEmpty()) {
            val key = pending.removeLast()
            requests.remove(key)?.cancel()
            branches.remove(key)?.page?.nodes?.forEach { if (it.id in branches) pending.add(it.id) }
        }
    }

    fun load(id: String) {
        val old = branches[id]
        if (old?.loading == true || old?.page != null && old.page.next == null) return
        val request = Expansion(old?.page, loading = true)
        branches[id] = request
        requests[id] = scope.launch {
            try {
                val more = browse(id, request.page?.next)
                if (branches[id] === request) {
                    branches[id] = Expansion(request.page?.append(more) ?: more)
                }
            } catch (cancelled: CancellationException) {
                throw cancelled
            } catch (error: Exception) {
                if (branches[id] !== request) return@launch
                if (error is IdentityError || error is RequestError && error.status in listOf(401, 403, 404)) {
                    collapse(id)
                    branches[id] = Expansion(failed = true)
                } else {
                    branches[id] = Expansion(request.page, failed = true)
                }
            }
        }
    }

    fun rows(root: DocsBranch): List<OutlineRow> = buildList {
        val pending = ArrayDeque<OutlineRow>()
        val seen = mutableSetOf(root.parent?.id)
        fun push(page: DocsBranch, depth: Int) {
            for (node in page.nodes.asReversed()) pending.add(OutlineRow(page, node, depth))
        }
        push(root, 0)
        while (pending.isNotEmpty()) {
            val row = pending.removeLast()
            if (row.footer) {
                add(row)
                continue
            }
            if (!seen.add(row.node.id)) continue
            add(row)
            val branch = branches[row.node.id] ?: continue
            val p = branch.page
            if (branch.failed || branch.loading || p == null || p.next != null || p.nodes.isEmpty() || p.offline) {
                pending.add(row.copy(footer = true))
            }
            p?.let { push(it, row.depth + 1) }
        }
    }
}
