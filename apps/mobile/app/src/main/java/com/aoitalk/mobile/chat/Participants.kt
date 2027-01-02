package com.aoitalk.mobile.chat

import androidx.compose.foundation.layout.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import com.aoitalk.mobile.MobileClient
import com.aoitalk.mobile.ProtocolError
import com.aoitalk.mobile.stringOrNull
import kotlinx.coroutines.CancellationException
import org.json.JSONObject

@Composable
internal fun Participants(
    client: MobileClient,
    project: String?,
    characters: List<Character>?,
    close: () -> Unit,
    done: (List<String>, List<String>, List<String>) -> Unit,
) {
    var users by remember { mutableStateOf<List<JSONObject>>(emptyList()) }
    var agents by remember { mutableStateOf<List<Agent>>(emptyList()) }
    var chosen by remember { mutableStateOf(setOf<String>()) }
    var busy by remember { mutableStateOf(true) }
    var error by remember { mutableStateOf<String?>(null) }
    var retry by remember { mutableIntStateOf(0) }
    var filter by remember { mutableStateOf("") }
    LaunchedEffect(project, retry) {
        busy = true
        error = null
        try {
            val params = mutableMapOf<String, String>()
            if (project != null) params["project_id"] = project
            val all = mutableListOf<JSONObject>()
            do {
                val query = params + mapOf("limit" to "200", "offset" to all.size.toString())
                val data = client.get("/api/conversations/participants/users", query).obj().checked()
                if (data.opt("project_readable") == false) throw DeliveryError("このプロジェクトを表示できません。")
                val part = data.objList("users")
                all += part
                if (data.opt("has_more") != true) break
                if (part.isEmpty()) throw ProtocolError()
            } while (true)
            users = all.distinctBy { it.requiredStr("id") }.filterNot { it.getString("id") == client.userId }
            if (characters != null) agents = Agent.read(client.get("/api/conversation-agents", params).obj())
        } catch (e: Exception) {
            if (e is CancellationException) throw e
            error = description(e)
        } finally { busy = false }
    }
    fun selected(prefix: String) = chosen.filter { it.startsWith(prefix) }.map { it.removePrefix(prefix) }
    Panel(if (characters == null) "会話に招待" else "グループを作成", close, buttons = {
        Button({
            done(selected("c:"), selected("u:"), selected("a:"))
            close()
        }, enabled = !busy && chosen.isNotEmpty()) { Text(if (characters == null) "招待" else "作成") }
    }) {
        if (busy) LinearProgressIndicator(Modifier.fillMaxWidth())
        Notice(error, { retry++ })
        OutlinedTextField(filter, { filter = it }, label = { Text("名前で絞り込む") }, singleLine = true)
        @Composable fun item(key: String, name: String, enabled: Boolean = true) {
            if (!name.contains(filter.trim(), true)) return
            Row(verticalAlignment = Alignment.CenterVertically) {
                Checkbox(key in chosen, {
                    chosen = if (it) chosen + key else chosen - key
                }, enabled = enabled)
                Text(name)
            }
        }
        if (characters != null) {
            Heading("キャラクター")
            characters.forEach { item("c:" + it.slug, it.name) }
            if (agents.isNotEmpty()) Heading("Agent")
            agents.forEach { item("a:" + it.id, it.label) }
        }
        Heading("ユーザー")
        users.forEach { row ->
            val label = row.stringOrNull("display_name") ?: row.textValue("username")
            val eligible = row.opt("eligible") == true
            item("u:" + row.requiredStr("id"), if (eligible) label else "$label（招待できません）", eligible)
        }
        if (!busy && users.isEmpty() && error == null) Note("招待できるユーザーはいません。")
    }
}
