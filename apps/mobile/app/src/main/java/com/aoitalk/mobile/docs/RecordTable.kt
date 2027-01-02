package com.aoitalk.mobile.docs

import com.aoitalk.mobile.*
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.async
import kotlinx.coroutines.awaitAll
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.sync.Semaphore
import kotlinx.coroutines.sync.withPermit
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject
import java.math.BigDecimal
import java.util.concurrent.atomic.AtomicLong

private const val MAX_BROWSE_PAGES = 25
private const val FETCH_CONCURRENCY = 4
private const val LOCAL_ROW_LIMIT = 1000

internal data class RecordTableTarget(
    val tag: JSONObject,
    val mode: String, // "app" or "records"
    val appKey: String? = null,
    // 台帳（registry_root_id）のレコード名は列の値の連結なので省く。それ以外は名前の列を出す
    val showTitle: Boolean = true,
)

internal data class RecordColumn(
    val id: String,
    val name: String,
    val fieldType: String,
    val systemKey: String,
)

internal data class RecordRow(
    val node: Node,
    val cells: Map<String, String>,
    val numbers: Map<String, Double> = emptyMap(),
)

internal data class RecordTableData(
    val target: RecordTableTarget,
    val columns: List<RecordColumn>,
    val rows: List<RecordRow>,
    val hiddenIds: Set<String>,
    val loadedCount: Int,
    val totalCount: Int,
    val loadingMore: Boolean,
)

internal fun resolveRecordTableTarget(node: Node, supertags: List<JSONObject>): RecordTableTarget? {
    if (supertags.isEmpty()) return null
    val appKey = node.raw.optJSONObject("display_props")?.str("supertag_app")?.trim().orEmpty()
    if (appKey.isNotEmpty()) {
        val matched = supertags.firstOrNull { it.str("system_key") == appKey } ?: return null
        return RecordTableTarget(matched, mode = "app", appKey = appKey)
    }
    if (node.kind == "search") return null
    val byRoot = supertags.firstOrNull {
        it.optJSONObject("config_json")?.str("registry_root_id") == node.id
    }
    if (byRoot != null) return RecordTableTarget(byRoot, mode = "records", showTitle = false)

    val title = node.title.trim()
    if (title.isEmpty()) return null
    val byName = supertags.firstOrNull { tag ->
        if (tag.str("name").trim() != title) return@firstOrNull false
        val layout = tag.optJSONObject("config_json")?.str("default_layout").orEmpty()
        // 表示形式の指定がない同名 Supertag（資料・感想など）は従来どおりアウトラインで読む
        layout == "table" || layout == "dashboard"
    } ?: return null
    return RecordTableTarget(byName, mode = "records")
}

internal fun resolveEagerRecordTable(node: Node, supertags: List<JSONObject>): Boolean {
    val appKey = node.raw.optJSONObject("display_props")?.str("supertag_app")?.trim().orEmpty()
    if (appKey.isNotEmpty()) return true
    val target = resolveRecordTableTarget(node, supertags) ?: return false
    return target.mode == "app" || target.tag.optJSONObject("config_json")?.str("registry_root_id") == node.id
}

internal fun finiteNumber(value: JSONObject?): Double? {
    val raw = value?.opt("value_number") as? Number ?: return null
    val d = raw.toDouble()
    return if (d.isFinite()) d else null
}

internal fun formatPlainNumber(number: Number): String {
    val d = number.toDouble()
    if (!d.isFinite()) return ""
    val longVal = d.toLong()
    if (d == longVal.toDouble()) return longVal.toString()
    return BigDecimal.valueOf(d)
        .setScale(3, java.math.RoundingMode.HALF_UP)
        .stripTrailingZeros()
        .toPlainString()
}

internal fun formatRecordCell(field: JSONObject, value: JSONObject?): String {
    if (value == null) return ""
    if (value.stringOrNull("target_node_id") != null) return "参照先"
    val type = field.str("field_type")
    if (type == "number") {
        val number = value.opt("value_number")
        if (number is Number) return formatPlainNumber(number)
    }
    if (type == "date") {
        val raw = value.label("value_datetime", "value_text").trim()
        return if (raw.length >= 10) raw.substring(0, 10) else raw
    }
    if (type == "checkbox") {
        return when (inputValue(value)) {
            "true" -> "はい"
            "false" -> "いいえ"
            else -> ""
        }
    }
    if (type == "options") {
        val json = value.opt("value_json")
        if (json is JSONArray) {
            return (0 until json.length())
                .mapNotNull { json.opt(it)?.toString()?.trim()?.takeIf(String::isNotEmpty) }
                .joinToString("、")
        }
        return inputValue(value).trim()
    }
    val number = value.opt("value_number")
    if (number is Number) return formatPlainNumber(number)
    return inputValue(value).trim()
}

internal fun collectRecordColumns(
    tag: JSONObject,
    fields: List<JSONObject>,
    supertagFields: List<JSONObject>,
    appKey: String? = null,
    allowUnlinkedFallback: Boolean = false,
): List<RecordColumn> {
    val tagId = tag.str("id")
    val linkOrder = mutableMapOf<String, Double>()
    val linkedIds = mutableSetOf<String>()
    for (link in supertagFields) {
        val sid = link.str("supertag_id")
        if (sid == tagId || (sid.isEmpty() && allowUnlinkedFallback)) {
            val fid = link.str("field_id")
            if (fid.isNotEmpty()) {
                linkedIds.add(fid)
                if (link.has("sort_order") && !link.isNull("sort_order") && fid !in linkOrder) {
                    linkOrder[fid] = link.optDouble("sort_order", Double.MAX_VALUE)
                }
            }
        }
    }

    val selected = mutableListOf<JSONObject>()
    val seen = mutableSetOf<String>()
    if (!appKey.isNullOrEmpty()) {
        val prefix = "${appKey}_"
        for (field in fields) {
            val fid = field.str("id")
            if (fid.isNotEmpty() && field.str("system_key").startsWith(prefix) && seen.add(fid)) {
                selected.add(field)
            }
        }
    }
    if (selected.isEmpty()) {
        for (field in fields) {
            val fid = field.str("id")
            if (fid.isEmpty()) continue
            val directMatch = field.str("supertag_id") == tagId || fid in linkedIds
            if (directMatch && seen.add(fid)) selected.add(field)
        }
    }
    if (selected.isEmpty() && allowUnlinkedFallback && supertagFields.isEmpty()) {
        for (field in fields) {
            val fid = field.str("id")
            if (fid.isNotEmpty() && seen.add(fid)) selected.add(field)
        }
    }

    val pinned = tag.strings("pinned_field_ids")
    val sorted = selected.sortedWith(
        compareBy<JSONObject> { field ->
            val idx = pinned.indexOf(field.str("id"))
            if (idx >= 0) idx else Int.MAX_VALUE
        }.thenBy { field ->
            linkOrder[field.str("id")] ?: Double.MAX_VALUE
        }.thenBy { field ->
            if (field.has("sort_order") && !field.isNull("sort_order")) field.optDouble("sort_order", Double.MAX_VALUE)
            else Double.MAX_VALUE
        }.thenBy { it.str("name") },
    )
    return sorted.map {
        RecordColumn(
            id = it.str("id"),
            name = it.str("name"),
            fieldType = it.str("field_type"),
            systemKey = it.str("system_key"),
        )
    }
}

internal fun buildLocalRecordTable(
    target: RecordTableTarget,
    candidates: List<Node>,
    sectionChildren: Map<String, List<String>>,
    nodeSupertags: List<JSONObject>,
    supertagFields: List<JSONObject>,
    fields: List<JSONObject>,
    fieldValues: List<JSONObject>,
    loadingMore: Boolean = false,
): RecordTableData? {
    val tagId = target.tag.str("id")
    if (tagId.isEmpty() || candidates.isEmpty()) return null
    val taggedNodeIds = nodeSupertags
        .asSequence()
        .filter { it.str("supertag_id") == tagId }
        .map { it.str("node_id") }
        .toSet()
    val matchedNodes = candidates.filter { it.id in taggedNodeIds }
    if (matchedNodes.isEmpty()) return null

    val columns = collectRecordColumns(target.tag, fields, supertagFields, target.appKey)
    if (columns.isEmpty()) return null

    val fieldById = fields.associateBy { it.str("id") }
    val valuesByKey = fieldValues.associateBy { it.str("node_id") to it.str("field_id") }
    val rows = matchedNodes.map { node ->
        val cells = mutableMapOf<String, String>()
        val numbers = mutableMapOf<String, Double>()
        for (col in columns) {
            val fieldDef = fieldById[col.id] ?: JSONObject().put("id", col.id).put("field_type", col.fieldType)
            val rowVal = valuesByKey[node.id to col.id]
            cells[col.id] = formatRecordCell(fieldDef, rowVal)
            finiteNumber(rowVal)?.let { numbers[col.id] = it }
        }
        RecordRow(node, cells, numbers)
    }
    val recordIds = matchedNodes.mapTo(mutableSetOf()) { it.id }
    val hiddenSections = sectionChildren.entries
        .filter { (_, ids) -> ids.isNotEmpty() && ids.all { it in recordIds } }
        .map { it.key }
    return RecordTableData(
        target = target,
        columns = columns,
        rows = rows,
        hiddenIds = recordIds + hiddenSections,
        loadedCount = if (loadingMore) 0 else candidates.size,
        totalCount = candidates.size,
        loadingMore = loadingMore,
    )
}

private data class ChildrenLoadResult(
    val nodes: List<Node>,
    val hasChildren: Set<String>,
    val failed: Boolean,
)

private suspend fun loadAllChildrenWithStatus(
    client: MobileClient,
    parentId: String,
    project: String?,
    initial: DocsBranch,
): ChildrenLoadResult {
    val nodes = mutableListOf<Node>()
    val seen = mutableSetOf<String>()
    val hasChildren = initial.hasChildren.toMutableSet()
    var failed = false
    fun append(list: List<Node>) {
        for (item in list) {
            if (seen.add(item.id)) nodes.add(item)
        }
    }
    append(initial.nodes)
    var cursor = initial.next
    var pageIndex = 1
    while (cursor != null && pageIndex < MAX_BROWSE_PAGES) {
        val next = try {
            client.browse(parentId, project, cursor)
        } catch (cancelled: CancellationException) {
            throw cancelled
        } catch (_: Exception) {
            failed = true
            break
        }
        append(next.nodes)
        hasChildren.addAll(next.hasChildren)
        val nextCursor = next.next
        if (nextCursor == null || nextCursor == cursor) break
        cursor = nextCursor
        pageIndex++
    }
    return ChildrenLoadResult(nodes, hasChildren, failed)
}

internal suspend fun loadAllChildren(
    client: MobileClient,
    parentId: String,
    project: String?,
    initial: DocsBranch,
): Pair<List<Node>, Set<String>> {
    val result = loadAllChildrenWithStatus(client, parentId, project, initial)
    return result.nodes to result.hasChildren
}

private fun buildRemoteSnapshot(
    target: RecordTableTarget,
    matchedEntries: List<Pair<Int, Pair<Node, JSONObject>>>,
    sectionChildren: Map<String, List<String>>,
    loadedCount: Int,
    totalCount: Int,
    loadingMore: Boolean,
    allowUnlinkedFallback: Boolean? = null,
): RecordTableData? {
    if (matchedEntries.isEmpty()) return null
    val tagId = target.tag.str("id")
    val ordered = matchedEntries.sortedBy { it.first }.map { it.second }
    val allFields = linkedMapOf<String, JSONObject>()
    val allLinks = mutableListOf<JSONObject>()
    var allSingleTag = true
    for ((_, details) in ordered) {
        val st = details.list("supertags")
        if (st.size != 1 || st[0].str("id") != tagId) allSingleTag = false
        for (f in details.list("fields")) allFields.putIfAbsent(f.str("id"), f)
        allLinks.addAll(details.list("supertag_fields"))
    }
    val columns = collectRecordColumns(
        target.tag,
        allFields.values.toList(),
        allLinks,
        target.appKey,
        allowUnlinkedFallback = allowUnlinkedFallback ?: allSingleTag,
    )
    if (columns.isEmpty()) return null
    val rows = ordered.map { (node, details) ->
        val values = details.list("field_values")
        val cells = mutableMapOf<String, String>()
        val numbers = mutableMapOf<String, Double>()
        for (col in columns) {
            val fieldDef = allFields[col.id] ?: JSONObject().put("id", col.id).put("field_type", col.fieldType)
            val rowVal = values.firstOrNull {
                it.str("field_id") == col.id && (it.str("node_id").isEmpty() || it.str("node_id") == node.id)
            }
            cells[col.id] = formatRecordCell(fieldDef, rowVal)
            finiteNumber(rowVal)?.let { numbers[col.id] = it }
        }
        RecordRow(node, cells, numbers)
    }
    val recordIds = ordered.mapTo(mutableSetOf()) { it.first.id }
    val hiddenSections = sectionChildren.entries
        .filter { (_, ids) -> ids.isNotEmpty() && ids.all { it in recordIds } }
        .map { it.key }
    return RecordTableData(
        target = target,
        columns = columns,
        rows = rows,
        hiddenIds = recordIds + hiddenSections,
        loadedCount = loadedCount,
        totalCount = totalCount,
        loadingMore = loadingMore,
    )
}

internal suspend fun loadRecordTable(
    client: MobileClient,
    page: DocsBranch,
    project: String?,
    knownTags: List<JSONObject>,
    previousRowIds: Set<String> = emptySet(),
    onFailure: (fallback: RecordTableData?) -> Unit = {},
    onUpdate: (RecordTableData?) -> Unit,
) {
    val parent = page.parent ?: return
    var tagFetchFailed = false
    val tags = when {
        knownTags.isNotEmpty() -> knownTags
        !page.offline -> {
            val remote = try {
                client.browse(null, project).tags
            } catch (cancelled: CancellationException) {
                throw cancelled
            } catch (_: Exception) {
                tagFetchFailed = true
                emptyList()
            }
            if (remote.isNotEmpty()) remote
            else try {
                client.localRows("knowledge_supertags", LOCAL_ROW_LIMIT)
                    .filter { it.str("docs_library_id").isEmpty() || it.str("docs_library_id") == parent.library }
            } catch (cancelled: CancellationException) {
                throw cancelled
            } catch (_: Exception) {
                emptyList()
            }
        }
        else -> try {
            client.localRows("knowledge_supertags", LOCAL_ROW_LIMIT)
                .filter { it.str("docs_library_id").isEmpty() || it.str("docs_library_id") == parent.library }
        } catch (cancelled: CancellationException) {
            throw cancelled
        } catch (_: Exception) {
            emptyList()
        }
    }
    val target = resolveRecordTableTarget(parent, tags)
    if (target == null) {
        if (tagFetchFailed && tags.isEmpty()) {
            onFailure(null)
        } else {
            onUpdate(null)
        }
        return
    }

    val directResult = loadAllChildrenWithStatus(client, parent.id, project, page)
    val directNodes = directResult.nodes
    val directHasChildren = directResult.hasChildren
    var childrenFailed = directResult.failed
    val candidates = mutableListOf<Node>()
    val seenCandidate = mutableSetOf<String>()
    val sectionChildren = mutableMapOf<String, List<String>>()

    if (target.mode == "app") {
        for (section in directNodes) {
            if (section.id !in directHasChildren) continue
            val firstBranch = try {
                client.browse(section.id, project)
            } catch (cancelled: CancellationException) {
                throw cancelled
            } catch (_: Exception) {
                childrenFailed = true
                continue
            }
            val grandResult = loadAllChildrenWithStatus(client, section.id, project, firstBranch)
            if (grandResult.failed) childrenFailed = true
            val grandChildren = grandResult.nodes
            if (grandChildren.isEmpty()) continue
            sectionChildren[section.id] = grandChildren.map { it.id }
            for (item in grandChildren) {
                if (seenCandidate.add(item.id)) candidates.add(item)
            }
        }
    }
    for (child in directNodes) {
        if (child.id in sectionChildren) continue
        if (seenCandidate.add(child.id)) candidates.add(child)
    }
    if (candidates.isEmpty()) {
        if (childrenFailed) onFailure(null) else onUpdate(null)
        return
    }

    val tagId = target.tag.str("id")
    if (page.offline) {
        val cachedMatched = mutableMapOf<Int, Pair<Node, JSONObject>>()
        val missed = mutableListOf<Pair<Int, Node>>()
        val sem = Semaphore(FETCH_CONCURRENCY)
        val lock = Any()
        coroutineScope {
            candidates.mapIndexed { index, child ->
                async(Dispatchers.IO) {
                    sem.withPermit {
                        ensureActive()
                        val info = try {
                            client.cachedGet(nodeUrl(child.id))?.obj()
                        } catch (cancelled: CancellationException) {
                            throw cancelled
                        } catch (_: Exception) {
                            null
                        }
                        ensureActive()
                        synchronized(lock) {
                            if (info != null) {
                                if (info.list("supertags").any { it.str("id") == tagId }) {
                                    cachedMatched[index] = child to info
                                }
                            } else {
                                missed.add(index to child)
                            }
                        }
                    }
                }
            }.awaitAll()
        }

        val merged = withContext(Dispatchers.Default) {
            val entries = cachedMatched.entries.map { it.key to it.value }.toMutableList()
            var hasLocalFallback = false
            if (missed.isNotEmpty()) {
                try {
                    val links = client.localRows("knowledge_node_supertags", LOCAL_ROW_LIMIT)
                    val stFields = client.localRows("knowledge_supertag_fields", LOCAL_ROW_LIMIT)
                    val fields = client.localRows("knowledge_fields", LOCAL_ROW_LIMIT)
                        .filter { it.str("docs_library_id").isEmpty() || it.str("docs_library_id") == parent.library }
                    val values = client.localRows("knowledge_field_values", LOCAL_ROW_LIMIT)

                    val tagsByNode = links.groupBy { it.str("node_id") }
                    val valuesByNode = values.groupBy { it.str("node_id") }
                    val fieldsArray = JSONArray(fields)
                    val stFieldsArray = JSONArray(stFields)

                    for ((index, child) in missed) {
                        val nodeTags = tagsByNode[child.id].orEmpty()
                        if (nodeTags.none { it.str("supertag_id") == tagId }) continue
                        hasLocalFallback = true
                        val supertagsArray = JSONArray(
                            nodeTags.map { JSONObject().put("id", it.str("supertag_id")) },
                        )
                        val nodeValuesArray = JSONArray(valuesByNode[child.id].orEmpty())
                        val synthetic = JSONObject()
                            .put("supertags", supertagsArray)
                            .put("fields", fieldsArray)
                            .put("supertag_fields", stFieldsArray)
                            .put("field_values", nodeValuesArray)
                        entries.add(index to (child to synthetic))
                    }
                } catch (cancelled: CancellationException) {
                    throw cancelled
                } catch (_: Exception) {
                    // Keep cached entries if local fallback fails.
                }
            }
            buildRemoteSnapshot(
                target = target,
                matchedEntries = entries,
                sectionChildren = sectionChildren,
                loadedCount = candidates.size,
                totalCount = candidates.size,
                loadingMore = false,
                allowUnlinkedFallback = if (hasLocalFallback) false else null,
            )
        }
        onUpdate(merged)
        return
    }

    // 1. ローカル同期済みキャッシュ（MemoryStore の上限 1000 件以内）から初期表示を構築する
    val localData = withContext(Dispatchers.Default) {
        try {
            val links = client.localRows("knowledge_node_supertags", LOCAL_ROW_LIMIT)
            val stFields = client.localRows("knowledge_supertag_fields", LOCAL_ROW_LIMIT)
            val fields = client.localRows("knowledge_fields", LOCAL_ROW_LIMIT)
                .filter { it.str("docs_library_id").isEmpty() || it.str("docs_library_id") == parent.library }
            val values = client.localRows("knowledge_field_values", LOCAL_ROW_LIMIT)
            buildLocalRecordTable(
                target,
                candidates,
                sectionChildren,
                links,
                stFields,
                fields,
                values,
                loadingMore = true,
            )
        } catch (cancelled: CancellationException) {
            throw cancelled
        } catch (_: Exception) {
            null
        }
    }
    // オンライン時はローカル一致があれば即プレビューを出しつつ、必ずサーバーの最新状態で上書きする
    if (localData != null) {
        onUpdate(localData)
    }

    val matchedByIndex = mutableMapOf<Int, Pair<Node, JSONObject>>()
    val failedNodeIds = mutableSetOf<String>()
    val sem = Semaphore(FETCH_CONCURRENCY)
    val lock = Any()
    val seqGen = AtomicLong(0L)
    var publishedSeq = 0L
    var loadedCount = 0
    var successCount = 0
    var dirty = 0

    coroutineScope {
        candidates.mapIndexed { index, child ->
            async(Dispatchers.IO) {
                sem.withPermit {
                    ensureActive()
                    var fetchFailed = false
                    val info = try {
                        client.get(nodeUrl(child.id), cache = true).obj()
                    } catch (cancelled: CancellationException) {
                        throw cancelled
                    } catch (error: Exception) {
                        if (error !is RequestError || (error.status != 404 && error.status != 403)) {
                            fetchFailed = true
                        }
                        null
                    }
                    ensureActive()
                    val step = synchronized(lock) {
                        loadedCount += 1
                        if (fetchFailed) failedNodeIds.add(child.id)
                        if (info != null) {
                            successCount += 1
                            if (info.list("supertags").any { it.str("id") == tagId }) {
                                matchedByIndex[index] = child to info
                            }
                        }
                        dirty += 1
                        if (candidates.size > FETCH_CONCURRENCY && dirty >= FETCH_CONCURRENCY) {
                            dirty = 0
                            Triple(
                                seqGen.incrementAndGet(),
                                matchedByIndex.entries.map { it.key to it.value },
                                loadedCount,
                            )
                        } else null
                    }
                    if (step != null) {
                        val (seq, entries, count) = step
                        val built = withContext(Dispatchers.Default) {
                            buildRemoteSnapshot(
                                target,
                                entries,
                                sectionChildren,
                                count,
                                candidates.size,
                                loadingMore = count < candidates.size,
                            )
                        }
                        if (built != null) {
                            withContext(Dispatchers.Main) {
                                ensureActive()
                                if (seq > publishedSeq) {
                                    publishedSeq = seq
                                    onUpdate(built)
                                }
                            }
                        }
                    }
                }
            }
        }.awaitAll()
    }

    val (finalEntries, lostKnownRecord) = synchronized(lock) {
        matchedByIndex.entries.map { it.key to it.value } to failedNodeIds.any { it in previousRowIds }
    }
    val finalSnapshot = withContext(Dispatchers.Default) {
        buildRemoteSnapshot(target, finalEntries, sectionChildren, candidates.size, candidates.size, loadingMore = false)
    }
    if (childrenFailed || successCount == 0 || lostKnownRecord) {
        val fallback = finalSnapshot ?: if (successCount == 0 && localData != null) {
            localData.copy(loadingMore = false, loadedCount = candidates.size)
        } else {
            null
        }
        onFailure(fallback)
    } else if (finalSnapshot != null) {
        onUpdate(finalSnapshot)
    } else {
        onUpdate(null)
    }
}
