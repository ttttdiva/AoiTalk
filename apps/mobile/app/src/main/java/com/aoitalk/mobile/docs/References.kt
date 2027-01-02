package com.aoitalk.mobile.docs

import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import com.aoitalk.mobile.*
import org.json.JSONObject
import java.io.IOException

internal data class PageLink(val id: String, val outgoing: Boolean, val title: String?, val relation: String)

internal fun resolvePageLinks(
    current: String, project: String?, edges: List<JSONObject>, known: List<JSONObject>, offline: Boolean,
): List<PageLink> {
    val available = known.asSequence().filter { row ->
        row.isNull("archived_at") && row.isNull("deleted_at") &&
            (project == null || row.str("project_id") == project) && row.str("id").isNotBlank()
    }.associateBy { it.str("id") }
    return edges.mapNotNull { edge ->
        if (!edge.isNull("deleted_at") || !edge.isNull("archived_at")) return@mapNotNull null
        val source = edge.stringOrNull("source_node_id") ?: return@mapNotNull null
        val target = edge.stringOrNull("target_node_id") ?: return@mapNotNull null
        val outgoing = source == current
        if (!outgoing && target != current || source == target) return@mapNotNull null
        val id = if (outgoing) target else source
        val row = available[id]
        // The sync store is never evidence of current permission for an unrelated
        // link. During offline fallback require both endpoints in the active snapshot.
        if (offline && (current !in available || row == null)) return@mapNotNull null
        val title = row?.let { Node(it) }?.takeIf { it.visible }?.let { page ->
            when {
                page.blank -> "空行"
                page.typed -> page.content?.lineSequence()?.firstOrNull()?.take(100)
                else -> page.label()
            }
        }
        PageLink(id, outgoing, title, edge.str("relation_type"))
    }.distinctBy { it.id to it.outgoing }
}

@Composable
internal fun References(client: MobileClient, node: Node, project: String?, show: (String) -> Unit) {
    Load(client.scope, node.id, project, fetch = {
        val info = try {
            client.get(nodeUrl(node.id), cache = true)
        } catch (_: IOException) { null }
        val offline = info?.offline != false
        val edges = info?.obj()?.list("edges") ?: client.localRows("knowledge_edges", 1000)
        val known = if (edges.isEmpty()) emptyList() else client.localRows(NODE_TABLE, 1000)
        resolvePageLinks(node.id, project, edges, known, offline) to offline
    }) { (links, offline) ->
        OfflineHint(offline)
        LazyColumn(Modifier.fillMaxSize()) {
            for (outgoing in listOf(false, true)) {
                val label = if (outgoing) "参照先" else "参照元"
                val section = links.filter { it.outgoing == outgoing }
                item { Heading(label + "（" + section.size + "）") }
                if (section.isEmpty()) item {
                    Notice(if (offline) "端末で確認できる参照はありません。" else "参照はありません。")
                }
                items(section, key = { it.outgoing.toString() + ":" + it.id }) { link ->
                    ItemRow(link.title ?: label + "を開く", link.relation) { show(link.id) }
                }
            }
        }
    }
}
