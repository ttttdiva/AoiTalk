package com.aoitalk.mobile.docs

import androidx.compose.foundation.layout.Column
import androidx.compose.runtime.Composable
import com.aoitalk.mobile.*
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject

private fun JSONObject.only(vararg allowed: String) = keys().asSequence().all { it in allowed }

private fun resolve(name: String, rows: List<JSONObject>): String? {
    if (name.isBlank()) return null
    return rows.firstOrNull { it.str("id") == name }?.str("id") ?: rows.singleOrNull {
        it.str("system_key").equals(name, true) || it.str("name").equals(name, true)
    }?.stringOrNull("id")
}

private fun matchesValue(row: JSONObject?, op: String, expected: String): Boolean {
    if (op == "not_set" || op == "is_not_set") return row == null
    if (row == null) return false
    if (op == "is_set") return true
    if (row.opt("value_json") is JSONArray && (op == "=" || op == "contains")) return expected in row.strings("value_json")
    val value = inputValue(row)
    if (op == "contains") return value.contains(expected, true)
    if (op == "=") return value == expected
    if (op == "!=") return value != expected
    val amount = (row.opt("value_number") as? Number)?.toDouble() ?: return false
    val other = expected.toDoubleOrNull()?.takeIf { it.isFinite() } ?: return false
    return when (op) {
        ">" -> amount > other
        "<" -> amount < other
        ">=" -> amount >= other
        "<=" -> amount <= other
        else -> false
    }
}

/** No partial evaluation. A missing or ambiguous field, a grouping, or an
 * unknown clause never broadens a saved search into an unfiltered listing. */
internal fun evaluateSearch(
    query: JSONObject,
    candidates: List<JSONObject>,
    fields: List<JSONObject>,
    values: List<JSONObject>,
    tags: List<JSONObject>,
    links: List<JSONObject>,
): List<JSONObject>? {
    if (!query.only("and", "sort", "group_by", "project_id", "limit") ||
        query.str("group_by").isNotEmpty() || query.str("project_id").isNotEmpty() ||
        query.has("and") && query.optJSONArray("and") == null ||
        query.has("limit") && query.opt("limit") !is Number) return null
    val sort = if (query.has("sort")) query.str("sort") else "updated_desc"
    if (sort !in setOf("updated_desc", "updated_asc", "title_asc", "title_desc")) return null
    var results = candidates.filter { it.str("title").isNotBlank() && it.isNull("archived_at") }
    val byField = values.associateBy { it.str("node_id") to it.str("field_id") }
    val tagIds = links.groupBy({ it.str("node_id") }, { it.str("supertag_id") })
    for (clause in query.list("and")) {
        val text = clause.label("q", "text")
        val tag = clause.label("tag", "tag_name", "tag_system_key", "supertag_system_key")
        val field = clause.label("field", "field_id")
        results = when {
            text.isNotEmpty() && clause.only("q", "text") -> results.filter { row ->
                row.str("title").contains(text, true) || Node(row).content?.contains(text, true) == true
            }
            field.isNotEmpty() && clause.only("field", "field_id", "op", "operator", "value") -> {
                val id = resolve(field, fields) ?: return null
                val op = clause.label("op", "operator").ifEmpty { "=" }
                if (op !in setOf("is_set", "is_not_set", "not_set", "=", "!=", "contains", ">", "<", ">=", "<=") ||
                    clause.opt("value") is JSONObject) return null
                val expected = if (clause.isNull("value")) "" else clause.get("value").toString()
                results.filter { row -> matchesValue(byField[row.str("id") to id], op, expected) }
            }
            tag.isNotEmpty() && clause.only("tag", "tag_name", "tag_system_key", "supertag_system_key", "include_descendants") -> {
                if (clause.has("include_descendants") && clause.opt("include_descendants") !is Boolean) return null
                val ids = mutableSetOf(resolve(tag, tags) ?: return null)
                if (clause.opt("include_descendants") != false) {
                    val children = tags.groupBy { it.str("parent_supertag_id") }
                    val queue = ArrayDeque(ids)
                    while (queue.isNotEmpty()) {
                        for (related in children[queue.removeFirst()].orEmpty()) {
                            val id = related.text("id")
                            if (ids.add(id)) queue.addLast(id)
                        }
                    }
                }
                results.filter { row -> tagIds[row.str("id")].orEmpty().any { it in ids } }
            }
            else -> return null
        }
    }
    val key = if (sort.startsWith("title")) "title" else "updated_at"
    val ordered = if (sort.endsWith("desc")) results.sortedByDescending { it.str(key) } else results.sortedBy { it.str(key) }
    return ordered.take(query.optInt("limit", 100).coerceIn(1, 500))
}

@Composable
internal fun SavedSearch(client: MobileClient, node: Node, project: String?, show: (String) -> Unit) {
    val query = node.raw.optJSONObject("query_json")
    if (query == null || node.library.isBlank()) {
        Notice("この検索の条件を確認できません。")
        return
    }
    Load(client, node.id, project, fetch = {
        val items = client.localRows(NODE_TABLE, 1000)
        val fields = client.localRows("knowledge_fields", 1000)
        val values = client.localRows("knowledge_field_values", 1000)
        val tags = client.localRows("knowledge_supertags", 1000)
        val links = client.localRows("knowledge_node_supertags", 1000)
        withContext(Dispatchers.Default) {
            val matching = evaluateSearch(query,
                items.filter { it.str("docs_library_id") == node.library && it.str("id") != node.id &&
                    (project == null || it.str("project_id") == project) },
                fields.filter { it.str("docs_library_id") == node.library }, values,
                tags.filter { it.str("docs_library_id") == node.library }, links)
            (matching != null) to matching.orEmpty()
        }
    }) { (supported, results) ->
        Column {
            if (!supported) Notice("端末で照合できない条件があります。")
            else {
                if (results.isEmpty()) Notice("該当するページがありません。")
                for (item in results) ItemRow(item.text("title"), item.str("description")) { show(item.text("id")) }
            }
        }
    }
}
