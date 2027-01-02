package com.aoitalk.mobile.docs

internal const val DEFAULT_DOCS_HISTORY_LIMIT = 20

internal data class DocsHistoryEntry(
    val nodeId: String,
    val tab: String,
    val title: String? = null,
    val fromReference: Boolean = false,
)

internal class DocsHistoryStack(private val maxSize: Int = DEFAULT_DOCS_HISTORY_LIMIT) {
    init {
        require(maxSize > 0) { "maxSize must be positive" }
    }

    private val entries = mutableListOf<DocsHistoryEntry>()

    val size: Int
        get() = entries.size

    fun isEmpty(): Boolean = entries.isEmpty()

    fun isNotEmpty(): Boolean = entries.isNotEmpty()

    fun peek(): DocsHistoryEntry? = entries.lastOrNull()

    fun snapshot(): List<DocsHistoryEntry> = entries.toList()

    fun push(
        originId: String,
        targetId: String?,
        tab: String,
        title: String? = null,
        fromReference: Boolean = false,
    ) {
        if (targetId == null || originId == targetId) return
        val cleanTitle = title?.trim()?.takeIf { it.isNotEmpty() }
        if (entries.lastOrNull()?.nodeId == originId) {
            entries[entries.lastIndex] = DocsHistoryEntry(
                nodeId = originId,
                tab = tab,
                title = cleanTitle ?: entries.last().title,
                fromReference = fromReference,
            )
            return
        }
        entries.add(
            DocsHistoryEntry(
                nodeId = originId,
                tab = tab,
                title = cleanTitle,
                fromReference = fromReference,
            ),
        )
        while (entries.size > maxSize) {
            entries.removeAt(0)
        }
    }

    fun pop(): DocsHistoryEntry? =
        if (entries.isEmpty()) null else entries.removeAt(entries.lastIndex)

    fun navigateToAncestor(ancestorId: String) {
        val index = entries.indexOfLast { it.nodeId == ancestorId }
        if (index >= 0) {
            while (entries.size > index) {
                entries.removeAt(entries.lastIndex)
            }
        } else {
            entries.clear()
        }
    }

    fun clear() {
        entries.clear()
    }
}

internal enum class DocsAddButtonMode { None, Inline, Fab }

internal fun resolveDocsAddButtonMode(
    canAdd: Boolean,
    hasRecordTable: Boolean,
    hasRecordSummary: Boolean,
    recordTableResolved: Boolean,
    recordSummaryResolved: Boolean,
): DocsAddButtonMode {
    if (!canAdd) return DocsAddButtonMode.None
    if (hasRecordTable || hasRecordSummary) return DocsAddButtonMode.Inline
    return if (recordTableResolved && recordSummaryResolved) DocsAddButtonMode.Fab else DocsAddButtonMode.None
}
