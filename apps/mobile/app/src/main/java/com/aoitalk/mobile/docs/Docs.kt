package com.aoitalk.mobile.docs

import com.aoitalk.mobile.*
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import org.json.JSONObject
import java.io.IOException
import java.time.Instant
import java.time.ZoneId
import java.util.UUID

internal const val DOCS = "/api/docs"
internal const val NODE_TABLE = "knowledge_nodes"
internal fun JSONObject.str(key: String) = opt(key) as? String ?: ""
internal fun JSONObject.list(key: String): List<JSONObject> = optJSONArray(key)?.objects().orEmpty()
internal fun JSONObject.strings(key: String): List<String> {
    val array = optJSONArray(key) ?: return emptyList()
    return List(array.length()) { array.getString(it) }
}
internal fun jstDay(now: Instant = Instant.now()): String =
    now.atZone(ZoneId.of("Asia/Tokyo")).toLocalDate().toString()
internal fun nodeUrl(id: String) = "$DOCS/nodes/" + segment(id)
internal fun lineEndings(value: String) = value.replace("\r\n", "\n").replace('\r', '\n')
internal fun titleValid(value: String): Boolean =
    value.isNotBlank() && '\n' !in value && '\r' !in value && value.codePointCount(0, value.length) <= 20_000

/** A node can be rendered only from the canonical title or a typed child.
 * Search mirrors are never used to reconstruct missing content. */
internal class Node(val raw: JSONObject, val localQueued: Boolean = false) {
    val id = raw.text("id")
    val key = raw.str("system_key").trim()
    val title = raw.str("title")
    val project = raw.stringOrNull("project_id")
    val parent = raw.stringOrNull("parent_id")
    val library = raw.str("docs_library_id")
    val description = raw.str("description")
    val updated = raw.stringOrNull("updated_at")
    val sortOrder: Double? = (raw.opt("sort_order") as? Number)?.toDouble()?.takeIf { it.isFinite() }
    val kind = raw.str("node_type")
    val body = raw.optJSONObject("body_json") ?: JSONObject()
    val block = if (body.str("format") == "doc_block") body.str("block_type") else ""
    val typed = block == "code" || block == "markdown"
    val content = if (typed) body.opt("content") as? String else null
    val blank = raw.opt("title") == "" && kind == "node" && block == "paragraph" &&
        body.opt("blank") == true && raw.opt("is_explicit_blank") == true
    val visible = id.isNotBlank() && (title.isNotBlank() || blank) && raw.isNull("archived_at")
    val canonical = key.startsWith("project_information:")
    private val life = raw.optJSONObject("lifecycle")
    private val writable = visible && raw.str("permission") in setOf("owner", "write") &&
        raw.opt("read_only") != true && raw.optJSONObject("display_props")?.opt("system_managed") != true &&
        key !in setOf("home", "project_information_root", "aoitalk_guide") &&
        listOf("aoitalk_guide:", "project_inbox:", "project_inbox_item:", "project_mail", "workspace_file_reference:")
            .none { key.startsWith(it) } && kind != "system" &&
        (life == null || (life.str("state") == "active" && life.opt("resolved") != false && life.opt("pointer_valid") != false))
    private fun allows(action: String) = life?.opt("can_$action") != false &&
        life?.optJSONObject("actions")?.opt(action) != false
    private val normal = writable && !canonical && life?.opt("canonical") != true &&
        kind !in setOf("search", "day") && (updated != null || localQueued)
    val edit = normal && (!typed || content != null) && allows("title") && allows("rename")
    val move = normal && allows("move")
    val archive = normal && allows("archive")
    val add = writable && kind != "search" && !blank && allows("child") &&
        (!canonical || (life?.opt("pointer_valid") == true && project != null))
    val tag = normal && !blank && allows("tag")
    val field = normal && !blank && allows("field")
    fun label(parentKey: String? = null): String = when {
        key == "project_information_root" -> "プロジェクト"
        parentKey == "home" && kind == "search" && title == "案件一覧" -> "プロジェクト一覧"
        else -> title
    }
}

internal data class DocsBranch(
    val parent: Node?, val nodes: List<Node>, val ancestors: List<JSONObject>, val hasChildren: Set<String>,
    val next: String?, val createRoot: Boolean, val offline: Boolean, val tags: List<JSONObject>,
) {
    fun append(other: DocsBranch): DocsBranch {
        if (parent?.id != other.parent?.id || (next != null && other.next == next)) throw ProtocolError()
        return other.copy(nodes = (nodes + other.nodes).distinctBy { it.id }, hasChildren = hasChildren + other.hasChildren,
            offline = offline || other.offline, tags = tags)
    }
    fun accepts(source: Node): Boolean = parent != null && parent.add && parent.id != source.id &&
        parent.id != source.parent && source.library.isNotBlank() && source.library == parent.library &&
        parent.project == source.project && ancestors.none { it.str("id") == source.id }
}

internal fun parsePage(data: JSONObject, parent: String?, project: String?, offline: Boolean): DocsBranch {
    val item = data.optJSONObject("parent")?.let(::Node)
    if (item?.id != parent || item?.visible == false ||
        (project != null && item != null && item.project != project)) throw ProtocolError()
    val nodes = data.getJSONArray("nodes").objects().map(::Node).filter { it.visible }
    if (nodes.any { it.id == parent || parent != null && it.parent != parent ||
            project != null && it.project != project } || nodes.distinctBy { it.id }.size != nodes.size) throw ProtocolError()
    return DocsBranch(item, nodes, data.list("ancestors"), data.strings("has_children_ids").toSet(),
        data.stringOrNull("next_cursor"), parent == null && project == null && data.opt("can_create_root") == true,
        offline, data.list("supertags"))
}

internal suspend fun MobileClient.browse(parent: String?, project: String?, cursor: String? = null): DocsBranch {
    val query = buildMap {
        put("limit", "40")
        if (parent != null) put("parent_id", parent)
        if (project != null) put("project_id", project)
        if (cursor != null) put("cursor", cursor)
    }
    return try {
        val result = get("$DOCS/browse", query, cache = true)
        withContext(Dispatchers.Default) { parsePage(result.obj(), parent, project, result.offline) }
    } catch (network: IOException) {
        // The user's encrypted sync snapshot can include pages never opened
        // through this endpoint. Never substitute it for a denial or 404.
        if (cursor != null) throw network
        val rows = localRows(NODE_TABLE, 1000)
        if (rows.isEmpty()) throw network
        withContext(Dispatchers.Default) { cachedBranch(rows, parent, project) }
    }
}

internal fun cachedBranch(rows: List<JSONObject>, parent: String?, project: String?): DocsBranch {
    val available = rows.asSequence().filter {
        it.isNull("archived_at") && (project == null || it.str("project_id") == project)
    }.map { raw ->
        // A partial sync row is evidence of prior visibility, never a write grant.
        Node(JSONObject(raw.toString()).put("permission", "read"))
    }.filter { it.visible }.associateBy { it.id }
    val current = parent?.let { available[it] ?: throw IOException("page unavailable offline") }
    val children = available.values.filter {
        if (project != null && parent == null) it.key == "project_information:$project"
        else it.parent == parent && (current == null || it.library == current.library)
    }.sortedWith(compareBy<Node> { it.raw.optDouble("sort_order", 0.0) }.thenBy { it.id })
    val path = mutableListOf<JSONObject>()
    val visited = mutableSetOf(parent)
    var ancestor = current?.parent
    while (ancestor != null && visited.add(ancestor)) {
        val node = available[ancestor] ?: break
        if (node.library != current?.library) break
        path += node.raw
        ancestor = node.parent
    }
    return DocsBranch(current, children, path.asReversed(), available.values.mapNotNull { it.parent }.toSet(),
        null, false, true, emptyList())
}

internal fun newData(
    id: String, parent: Node?, format: String, title: String, content: String, description: String,
    sortOrder: Double? = null,
): JSONObject {
    require(parent?.add != false && format in setOf("paragraph", "heading_2", "blank", "markdown", "code"))
    require(format != "blank" || parent != null)
    require(format == "blank" || titleValid(title))
    val result = JSONObject().put("id", id).put("node_type", "node").put("title", if (format == "blank") "" else title)
    if (description.isNotEmpty() && format != "blank") result.put("description", lineEndings(description))
    if (sortOrder != null) result.put("sort_order", sortOrder)
    if (parent != null) {
        result.put("parent_id", parent.id).put("project_id", parent.project)
        val body = JSONObject().put("format", "doc_block").put("block_type", if (format == "blank") "paragraph" else format)
        if (format == "code" || format == "markdown") body.put("label", title).put("content", lineEndings(content))
        if (format == "blank") body.put("blank", true)
        result.put("body_json", body)
    }
    return result
}

internal fun mergeNode(result: JSONObject, previous: Node? = null, fallbackPermission: String? = null): Node {
    val merged = previous?.let { JSONObject(it.raw.toString()) } ?: JSONObject()
    val keys = result.keys()
    while (keys.hasNext()) {
        val key = keys.next()
        merged.put(key, result.opt(key))
    }
    val access = result.str("access")
    if (access in setOf("read", "write", "owner")) {
        merged.put("permission", access)
    } else if (merged.str("permission").isBlank() && !fallbackPermission.isNullOrBlank()) {
        merged.put("permission", fallbackPermission)
    }
    return Node(merged)
}

internal fun editData(node: Node, title: String, content: String, description: String): JSONObject {
    require(node.edit && titleValid(title))
    val data = JSONObject()
    if (title != node.title) data.put("title", title)
    if (description != node.description) data.put("description", lineEndings(description))
    if (node.typed && (title != node.title || content != node.content)) {
        val next = JSONObject(node.body.toString()).put("label", title).put("content", lineEndings(content))
        data.put("body_json", next)
    } else if (node.blank) {
        val next = JSONObject(node.body.toString())
        next.remove("blank")
        data.put("body_json", next)
    }
    return data
}

internal data class Mutation(val action: String, val id: String, val data: JSONObject, val base: String? = null)
internal suspend fun MobileClient.commit(change: Mutation, offline: Boolean, applied: (JSONObject) -> Unit = {}): Boolean {
    if (offline) {
        // Enqueue only before any network write. Never interpret a lost HTTP response as a new edit.
        val action = when (change.action) {
            "move" -> "update"
            "archive", "delete" -> "delete"
            else -> change.action
        }
        val patch = if (change.action == "move") {
            JSONObject().put("parent_id", change.data.text("new_parent_id")).apply {
                val order = (change.data.opt("sort_order") as? Number)?.toDouble()?.takeIf { it.isFinite() }
                if (order != null) put("sort_order", order)
            }
        } else change.data
        queueEdit(NODE_TABLE, action, change.id, patch, change.base)
        return false
    }
    if (change.action == "delete" || change.action == "archive") {
        val reply = send("DELETE", nodeUrl(change.id), body = null, expectedUpdatedAt = change.base).obj()
        val deleted = reply.optBoolean("deleted", false) ||
            reply.optJSONObject("node")?.let { !it.isNull("archived_at") } == true
        if (!deleted) throw ProtocolError()
        applied(reply.optJSONObject("node") ?: JSONObject().put("id", change.id).put("deleted", true))
        return true
    }
    val path = when (change.action) {
        "create" -> "$DOCS/nodes"
        "update" -> nodeUrl(change.id)
        "move" -> nodeUrl(change.id) + "/move"
        else -> throw ProtocolError()
    }
    val result = send(if (change.action == "update") "PATCH" else "POST", path, change.data,
        expectedUpdatedAt = change.base).obj().getJSONObject("node")
    if (result.str("id") != change.id ||
        change.action == "move" && result.str("parent_id") != change.data.str("new_parent_id")) throw ProtocolError()
    applied(result)
    return true
}

internal data class Results(val items: List<JSONObject>, val offline: Boolean, val more: Boolean)
internal suspend fun MobileClient.findDocs(text: String, project: String?, limit: Int = 40, tag: String = ""): Results {
    val params = buildMap {
        put("q", text)
        put("limit", limit.toString())
        if (project != null) put("project", project)
        if (tag.isNotEmpty()) put("tag", tag)
    }
    return try {
        val response = get("$DOCS/search", params, cache = true)
        val matches = response.obj().getJSONArray("results").objects().filter {
            it.str("title").isNotBlank() && (project == null || it.str("project_id") == project)
        }
        Results(matches, response.offline, matches.size == limit)
    } catch (error: IOException) {
        val snapshot = localRows(NODE_TABLE, 1000)
        if (snapshot.isEmpty()) throw error
        val catalog = if (tag.isNotEmpty()) localRows("knowledge_supertags", 1000) else emptyList()
        val links = if (tag.isNotEmpty()) localRows("knowledge_node_supertags", 1000) else emptyList()
        withContext(Dispatchers.Default) {
            val clauses = org.json.JSONArray()
            if (tag.isNotEmpty()) clauses.put(JSONObject().put("tag_name", tag))
            if (text.isNotEmpty()) clauses.put(JSONObject().put("text", text))
            val hits = evaluateSearch(JSONObject().put("and", clauses).put("limit", limit + 1),
                snapshot.filter { project == null || it.str("project_id") == project },
                emptyList(), emptyList(), catalog, links) ?: throw error
            Results(hits.take(limit), true, hits.size > limit)
        }
    }
}

internal suspend fun MobileClient.openToday(day: String): String {
    try {
        val reply = get("$DOCS/today", mapOf("date" to day), cache = true)
        val node = reply.obj().getJSONObject("node")
        if (node.str("day_date") != day) throw ProtocolError()
        return node.text("id")
    } catch (error: IOException) {
        return localRows(NODE_TABLE, 1000).firstOrNull {
            it.str("day_date") == day && it.isNull("archived_at") && it.isNull("project_id")
        }?.text("id") ?: throw error
    }
}

internal fun newId(): String = UUID.randomUUID().toString()
