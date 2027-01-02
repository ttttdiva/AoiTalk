package com.aoitalk.mobile.operations

import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.aoitalk.mobile.*
import com.aoitalk.mobile.chat.skillHints
import org.json.JSONObject

@Composable
private fun <T : Any> Records(client: MobileClient, title: String, close: () -> Unit,
                              read: suspend () -> T, content: @Composable (T) -> Unit) {
    val online by client.online.collectAsStateWithLifecycle()
    val access by client.permissionRevision.collectAsStateWithLifecycle()
    var revision by remember { mutableIntStateOf(0) }
    Column(Modifier.fillMaxSize().padding(horizontal = 12.dp)) {
        PageTitle(title, close) { revision++ }
        if (!online) Notice("オフライン")
        else Load(client, access, revision, fetch = read, content = content)
    }
}

@Composable
internal fun HealthRecords(client: MobileClient, open: (String) -> Unit, close: () -> Unit) {
    Records(client, "健康", close, { client.get("/api/personal-health/overview").obj() }) { data ->
        val today = data.strings("today_summary_lines")
        val plans = data.rows("upcoming_care_plans") + data.rows("active_goals")
        val logs = data.rows("recent_logs")
        LazyColumn {
            if (today.isEmpty() && plans.isEmpty() && logs.isEmpty()) item { Notice("健康の記録はありません。") }
            if (today.isNotEmpty()) item { ItemRow("今日", today.joinToString("\n")) }
            items(plans.distinctBy { it.label("id") }) { plan ->
                val task = plan.stringOrNull("linked_task_id")
                ItemRow(plan.label("title").ifBlank { "健康の予定" }, plan.stringOrNull("due_date"),
                    task?.let { "タスクを開く" }, task?.let { { open("tasks/$it") } })
            }
            items(logs) { row ->
                ItemRow(row.label("summary").ifBlank { "体調の記録" }, row.label("notes"), row.label("logged_date_jst"))
            }
        }
    }
}

internal fun postState(row: JSONObject) = when (row.label("status")) {
    "published" -> "公開済み"
    "archived" -> "整理済み"
    "in_progress" -> "制作中"
    "ready" -> "準備完了"
    else -> when (row.label("stock_status")) {
        "needs_review" -> "確認待ち"
        "awaiting_adoption" -> "採用待ち"
        else -> "下書き"
    }
}

@Composable
internal fun SocialPosts(client: MobileClient, close: () -> Unit) {
    Records(client, "SNS", close, {
        val path = "/api/operations/media"
        val owner = client.get("$path/brand-portfolio").obj().required("owner_user_id")
        if (owner != client.userId) throw ProtocolError()
        client.get("$path/stock", mapOf("limit" to "500")).array().objects().filter {
            it.required("owner_user_id") == owner
        }.onEach { it.required("id") }
    }) { posts ->
        var query by rememberSaveable { mutableStateOf("") }
        TextFieldLine("投稿を検索", query, { query = it })
        val visible = posts.filter { row -> listOf("brand_name", "title", "brief").any { row.label(it).contains(query, true) } }
        LazyColumn {
            if (visible.isEmpty()) item { Notice(if (posts.isEmpty()) "投稿はありません。" else "条件に合う投稿はありません。") }
            items(visible, key = { it.required("id") }) { row ->
                var expanded by rememberSaveable { mutableStateOf(false) }
                ItemRow(row.label("title").ifBlank { "無題" }, if (expanded) null else row.label("brief"),
                    listOf(row.label("brand_name"), postState(row)).filter(String::isNotBlank).joinToString(" · ")) {
                    expanded = !expanded
                }
                if (expanded) Text(row.label("brief"), style = MaterialTheme.typography.bodyMedium)
            }
        }
    }
}

@Composable
internal fun SkillList(client: MobileClient, close: () -> Unit) {
    val project by client.projectId.collectAsStateWithLifecycle()
    key(project) {
        Records(client, "スキル", close, {
            val query = project?.let { mapOf("project_id" to it) }.orEmpty()
            skillHints(client.get("/api/skills", query).obj().rows("skills"))
        }) { skills ->
            LazyColumn {
                if (skills.isEmpty()) item { Notice("利用できるスキルはありません。") }
                items(skills, key = { it.token }) { ItemRow(it.token) }
            }
        }
    }
}
