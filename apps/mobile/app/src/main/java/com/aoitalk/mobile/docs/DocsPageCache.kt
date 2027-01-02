package com.aoitalk.mobile.docs

import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.runtime.snapshots.Snapshot
import com.aoitalk.mobile.MobileClient
import com.aoitalk.mobile.TabScroll
import com.aoitalk.mobile.TabSlot
import kotlinx.coroutines.CoroutineScope

internal const val DEFAULT_DOCS_PAGE_CACHE_SIZE = 8

internal data class DocsPageKey(
    val scope: String,
    val project: String?,
    val nodeId: String,
    val permission: Long = 0L,
)

/**
 * In-memory per-page state owned by [com.aoitalk.mobile.WorkspaceScreenState].
 * Holds only lightweight UI state, scroll coordinates, and already-fetched snapshots
 * (never compositions, callbacks, coroutines, or persistent disk writes).
 */
internal class DocsPageState {
    val branchSlot = TabSlot<DocsBranch>()
    val panelState = RecordPanelState()
    val scroll = TabScroll()
    /** 画面を離れる時の展開状態。位置より先に復元し、本体を読み直した時は枝も更新する。 */
    var expansion: DocsExpansionSnapshot? = null
    var recordTable: RecordTableData? = null
    var benchmarkRuns: Map<String, BenchmarkRunMeta> = emptyMap()
    var benchmarkRecord: BenchmarkRecordSummary? = null
}

/**
 * タブ往復で画面が破棄される前に保存する、展開中の行と読み込み済みの枝。
 * [body] は保存時の開いたページの実体で、戻った後に本体が読み直されたかを判別する。
 * 持ち主・接続先・プロジェクト・権限が変わるのは DocsPageKey が変わることなので、
 * このsnapshotも一緒に捨てられる。
 */
internal class DocsExpansionSnapshot(
    val body: DocsBranch,
    val branches: Map<String, Expansion>,
)

/**
 * 同じページに戻った時に、位置より先に展開と枝を復元できるか。
 * 本体の再取得中（current == false）でも、先に枝を戻しておかないと行数が縮み
 * スクロール位置が先頭へ戻るため、同じ本体を表示している復帰では復元する。
 */
internal fun expansionRestorable(saved: DocsExpansionSnapshot?, body: DocsBranch): Boolean =
    saved != null && saved.branches.isNotEmpty() && saved.body === body

/** 現在の本体が、展開状態と同期済みの本体から読み直されたか。 */
internal fun expansionNeedsRefresh(syncedBody: DocsBranch, currentBody: DocsBranch, current: Boolean): Boolean =
    current && syncedBody !== currentBody

/**
 * ページ表示（DocsPageKey 単位）で共有する本文・展開ツリー・アウトライン編集の状態。
 * initial が再取得で差し替わっても同じインスタンスと [page] 状態を保ち、
 * OutlineSession・離脱時の保存・描画が常に今表示している最新の本文を読み書きする。
 */
internal class DocumentPageController(
    scope: CoroutineScope,
    client: MobileClient,
    edits: InlineEdits,
    project: String?,
    initial: DocsBranch,
    private val pages: TabSlot<DocsBranch>,
    private val pageState: DocsPageState?,
    isOffline: () -> Boolean,
    newIdProvider: () -> String = ::newId,
    browseBranch: suspend (String, String?) -> DocsBranch = { id, cursor -> client.browse(id, project, cursor) },
    reloadRoot: suspend (String?) -> DocsBranch = { parentId -> client.browse(parentId, project) },
    loadRootNext: suspend (DocsBranch) -> DocsBranch = { currentPage ->
        val cursor = currentPage.next
        if (cursor == null) currentPage
        else currentPage.append(client.browse(currentPage.parent?.id, project, cursor))
    },
) {
    var page by mutableStateOf(initial)
        private set
    private var lastInitial: DocsBranch = initial
    private var syncedBody: DocsBranch = pageState?.expansion?.body ?: initial

    val tree: DocTree = DocTree(scope, browseBranch).also { restored ->
        // タブ往復からの復帰では、本体の再取得中でも位置より先に展開と枝を戻す。
        val saved = pageState?.expansion
        if (saved != null && expansionRestorable(saved, initial)) restored.restore(saved.branches)
    }

    val outline: OutlineSession = OutlineSession(
        scope = scope,
        client = client,
        edits = edits,
        tree = tree,
        getRootPage = { page },
        setRootPage = { next -> updatePage(next) },
        loadRootNextPage = loadRootNext,
        onFocusRequest = {},
        newIdProvider = newIdProvider,
        reloadRootPage = {
            val previous = page
            val targetCount = previous.nodes.count { !outline.isUnsentDraft(it) }
            var refreshed = reloadRoot(previous.parent?.id)
            while (refreshed.nodes.size < targetCount && refreshed.next != null) {
                val more = loadRootNext(refreshed)
                if (more.nodes.size <= refreshed.nodes.size) break
                refreshed = more
            }
            updatePage(refreshed)
            refreshed
        },
        isOffline = isOffline,
    )

    /**
     * 再取得で新しい [incoming] が届いた時に、描画前（同一フレーム内）に [page] を更新する。
     * 未送信のローカル下書きは消さずに新しい本文へ引き継ぎ、TabSlot 側の参照も揃える。
     */
    fun syncInitial(incoming: DocsBranch): DocsBranch {
        if (lastInitial === incoming) return Snapshot.withoutReadObservation { page }
        val previous = Snapshot.withoutReadObservation { page }
        lastInitial = incoming
        val preservedParents = tree.parentsWithMatchingInSubtree(outline::isUnsentDraft)
        val merged = mergePreservedDrafts(
            before = previous,
            fresh = incoming,
            isDraft = outline::isUnsentDraft,
            preservedParentIds = preservedParents,
        )
        if (merged !== incoming) {
            pages.extend(incoming, merged)
        }
        page = merged
        return merged
    }

    fun updatePage(next: DocsBranch) {
        pages.extend(page, next)
        page = next
    }

    suspend fun refreshIfNeeded(incoming: DocsBranch, current: Boolean) {
        if (expansionNeedsRefresh(syncedBody, incoming, current)) {
            syncedBody = incoming
            tree.refreshExpanded(
                root = page,
                serverHasChildren = incoming.hasChildren,
                isDraft = outline::isUnsentDraft,
            )
        }
    }

    fun onDispose() {
        outline.onLeave()
        // 展開と読み込み済みの枝を、位置と同じ仕組みに保存する。空の下書きを捨ててから残す。
        val snap = tree.snapshot()
        pageState?.expansion = if (snap.isEmpty()) null else DocsExpansionSnapshot(page, snap)
    }
}

internal class DocsPageCache(private val maxEntries: Int = DEFAULT_DOCS_PAGE_CACHE_SIZE) {
    init {
        require(maxEntries > 0) { "maxEntries must be positive" }
    }

    private val entries = object : LinkedHashMap<DocsPageKey, DocsPageState>(16, 0.75f, true) {
        override fun removeEldestEntry(
            eldest: MutableMap.MutableEntry<DocsPageKey, DocsPageState>,
        ): Boolean = size > maxEntries
    }

    @Synchronized
    fun get(key: DocsPageKey): DocsPageState? = entries[key]

    @Synchronized
    fun getOrPut(key: DocsPageKey): DocsPageState = entries.getOrPut(key) { DocsPageState() }

    @Synchronized
    fun remove(key: DocsPageKey) {
        entries.remove(key)
    }

    @Synchronized
    fun clear() {
        entries.clear()
    }

    @Synchronized
    fun size(): Int = entries.size

    @Synchronized
    fun contains(key: DocsPageKey): Boolean = entries.containsKey(key)

    /**
     * Looks up a cached benchmark record summary for [nodeId] within the same account scope,
     * project, and permission revision. Checks the record page itself first, then any cached
     * benchmark parent table so opening a record from a list renders values immediately.
     */
    @Synchronized
    fun findBenchmarkRecord(
        scope: String,
        project: String?,
        nodeId: String,
        permission: Long = 0L,
    ): BenchmarkRecordSummary? {
        val directKey = DocsPageKey(scope, project, nodeId, permission)
        entries[directKey]?.benchmarkRecord?.let { return it }
        for ((key, state) in entries) {
            if (key.scope != scope || key.project != project || key.permission != permission) continue
            val table = state.recordTable ?: continue
            if (table.target.appKey != BENCHMARK_APP_KEY) continue
            val row = table.rows.firstOrNull { it.node.id == nodeId } ?: continue
            buildBenchmarkRecordSummaryFromRow(row, table.columns)?.let { return it }
        }
        return null
    }
}

/**
 * Merges a background [incoming] record-table emission into [current] without shrinking the
 * row count or clearing an already-rendered table while progressive updates are still running.
 */
internal fun mergeRecordTableUpdate(
    current: RecordTableData?,
    incoming: RecordTableData?,
): RecordTableData? {
    if (incoming == null) return null
    if (!incoming.loadingMore) return incoming
    val sameTag = current != null && current.target.tag.str("id") == incoming.target.tag.str("id")
    if (sameTag) {
        return current!!.copy(
            loadedCount = incoming.loadedCount,
            totalCount = incoming.totalCount,
            loadingMore = true,
        )
    }
    if (current != null) {
        // Keep the existing rendered table intact until the replacement load finishes.
        return current.copy(
            loadedCount = incoming.loadedCount,
            totalCount = incoming.totalCount,
            loadingMore = true,
        )
    }
    val isBenchmark = incoming.target.appKey == BENCHMARK_APP_KEY
    if (isBenchmark && incoming.loadedCount > 0) {
        // First-ever benchmark load without cache: wait until completion so charts do not jump.
        return null
    }
    return incoming
}

/**
 * Retains the previously displayed table when a background refresh fails, clearing only the
 * in-progress indicator.
 */
internal fun retainRecordTableOnFailure(current: RecordTableData?): RecordTableData? =
    current?.copy(loadingMore = false)
