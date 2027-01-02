package com.aoitalk.mobile.operations

import androidx.activity.compose.BackHandler
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.aoitalk.mobile.*
import org.json.JSONObject
import androidx.compose.foundation.text.selection.SelectionContainer
import java.util.UUID

private val resourceLabels = mapOf(
    "free" to "空き", "in_use" to "使用中", "full" to "満員", "stale" to "応答を確認中", "offline" to "オフライン",
    "expired" to "期限切れ", "released" to "解放済み", "force_released" to "強制解放済み",
    "auto_released_stale" to "自動解放済み", "confirming" to "照合中",
)

@Composable
internal fun Resources(client: MobileClient, open: (String) -> Unit, close: () -> Unit) {
    val online by client.online.collectAsStateWithLifecycle()
    var revision by remember { mutableIntStateOf(0) }
    var selected by remember { mutableStateOf<String?>(null) }
    fun up() { if (selected == null) close() else selected = null }
    BackHandler { up() }
    Column(Modifier.fillMaxSize()) {
        PageTitle("共有リソース", ::up) { revision++ }
        Load(client, online, revision, fetch = {
            val data = client.get("/api/resources").obj()
            val summary = data.getJSONObject("summary")
            summary to data.getJSONArray("resources").objects().onEach { it.required("id") }
        }) { (summary, rows) ->
            val row = rows.find { it.opt("id") == selected }
            if (row == null) {
                Text("空き " + summary.optInt("free") + "　使用中 " + summary.optInt("in_use") +
                    "　待機 " + summary.optInt("waiting"), Modifier.padding(vertical = 8.dp))
                LazyColumn(Modifier.fillMaxSize()) {
                    if (rows.isEmpty()) item { Notice("共有リソースが登録されていません。") }
                    items(rows) { resource ->
                        ItemRow(resource.label("name"), resource.label("subtitle"), resourceLabels[resource.label("state")]) {
                            selected = resource.required("id")
                        }
                    }
                }
            } else Sheet {
                Section(row.label("name"))
                Text(row.label("subtitle"))
                row.optJSONObject("capacity")?.let { capacity ->
                    Text("同時実行枠　" + display(capacity.opt("slots_used")).ifBlank { "未計測" } + " / " + capacity.opt("slots_total"))
                    if (!capacity.isNull("vram_total_mb")) Text("VRAM　" + display(capacity.opt("vram_used_mb")).ifBlank { "未計測" } +
                        " / " + capacity.opt("vram_total_mb") + " MB")
                }
                Section("使用中")
                val holders = row.rows("holders")
                if (holders.isEmpty()) Text("現在の使用者はいません。")
                holders.forEach { holder ->
                    val card = holder.optJSONObject("card")
                    ItemRow(holder.optJSONObject("holder")?.label("name").orEmpty(), card?.label("title"),
                        stamp(holder.stringOrNull("acquired_at")), card?.stringOrNull("id")?.let { { open("work/" + it) } })
                    holder.stringOrNull("stale_reason")?.let { Notice(it) }
                }
                val queue = row.rows("queue")
                if (queue.isNotEmpty()) Section("待機中")
                queue.forEach { wait ->
                    ItemRow(wait.optInt("position").toString() + "　" + wait.optJSONObject("waiter")?.label("name").orEmpty(),
                        wait.label("reason_text"), stamp(wait.stringOrNull("requested_at")))
                }
                Section("過去24時間の使用履歴")
                Load(client, selected, revision, fetch = {
                    client.get("/api/resources/" + segment(row.required("id")) + "/history",
                        mapOf("hours" to "24")).array().objects()
                }) { records ->
                    if (records.isEmpty()) Text("使用履歴はありません。")
                    records.forEach { record ->
                        ItemRow(record.optJSONObject("holder")?.label("name").orEmpty(),
                            resourceLabels[record.label("end")], stamp(record.stringOrNull("acquired_at")),
                            record.optJSONObject("card")?.stringOrNull("id")?.let { { open("work/" + it) } })
                    }
                }
            }
        }
    }
}

private const val AGENTS = "/api/agents"
private val agentStates = mapOf("draft" to "下書き", "active" to "活動中", "paused" to "休止", "retired" to "引退")

private suspend fun canManage(client: MobileClient): Boolean = try {
    client.get(AGENTS + "/catalog").obj().flag("can_manage")
} catch (error: RequestError) {
    if (error.status != 403) throw error
    false
}

@Composable
internal fun Agents(client: MobileClient, open: (String) -> Unit, close: () -> Unit) {
    val online by client.online.collectAsStateWithLifecycle()
    val action = rememberAction(client)
    var agent by remember { mutableStateOf<JSONObject?>(null) }
    var creating by remember { mutableStateOf(false) }
    var name by remember { mutableStateOf("") }
    var search by remember { mutableStateOf("") }
    val createKey = remember(name) { UUID.randomUUID().toString() }
    fun up() {
        if (agent == null && !creating) close()
        else { agent = null; creating = false; action.refresh() }
    }
    BackHandler { up() }
    Column(Modifier.fillMaxSize()) {
        PageTitle("エージェント", ::up) { if (!action.busy) { agent = null; action.refresh() } }
        ActionStatus(action)
        Load(client, online, action.revision, fetch = {
            client.get(AGENTS).rows("agents").onEach { it.required("id") } to canManage(client)
        }) { (agents, edit) ->
            if (agent != null) {
                AgentView(client, requireNotNull(agent), edit, open, ::up)
            } else if (creating) {
                Sheet {
                    TextFieldLine("エージェント名", name, { name = it }, enabled = !action.busy)
                    Button({
                        action.run {
                            if (!canManage(client)) throw RequestError(403)
                            val saved = client.send("POST", AGENTS,
                                JSONObject().put("display_name", name.trim()).put("idempotency_key", createKey)).obj()
                            saved.getJSONObject("agent").required("id")
                            name = ""
                            up()
                        }
                    }, enabled = edit && online && !action.busy && name.isNotBlank()) { Text("作成") }
                }
            } else {
                if (edit) TextButton({ creating = true }, enabled = online) { Text("＋ 作成") }
                TextFieldLine("名前を検索", search, { search = it })
                val visible = agents.filter { it.label("display_name").contains(search, true) }
                LazyColumn(Modifier.fillMaxSize()) {
                    if (visible.isEmpty()) item { Notice("該当する項目はありません。") }
                    items(visible) { row ->
                        ItemRow(row.label("display_name"), row.label("slug"),
                            agentStates[row.label("state")]) { agent = row }
                    }
                }
            }
        }
    }
}

@Composable
private fun AgentView(
    client: MobileClient, agent: JSONObject, editable: Boolean, open: (String) -> Unit, close: () -> Unit,
) {
    val path = AGENTS + "/" + segment(agent.required("id"))
    val action = rememberAction(client, path)
    var editing by remember { mutableStateOf(false) }
    var state by remember { mutableStateOf("") }
    val online by client.online.collectAsStateWithLifecycle()
    BackHandler(editing) { if (!action.busy) editing = false }
    Load(client, path, action.revision, fetch = {
        client.get(path + "/revisions").rows("revisions").sortedByDescending { it.getInt("version") }
    }) { history ->
        val head = history.firstOrNull()
        if (editing) {
            AgentEditor(client, agent, head) { editing = false; action.refresh("新しい版を保存しました。") }
        } else Sheet {
            Section(agent.label("display_name"))
            ActionStatus(action)
            Text(agentStates[agent.label("state")].orEmpty())
            if (head == null) Notice("役割はまだ設定されていません。")
            else {
                Text("第" + head.optInt("version") + "版  ·  " + stamp(head.stringOrNull("created_at")))
                for ((field, label) in agentFields) {
                    head.stringOrNull(field)?.let { Section(label); SelectionContainer { Text(it) } }
                }
                Section("利用できる機能")
                Text(head.strings("capability_ceiling").joinToString("、").ifBlank { "指定なし" })
                Text(head.strings("tool_ids").joinToString("、").ifBlank { "個別の指定なし" })
                val routes = head.optJSONObject("effective_model_routes")
                if (routes != null) {
                    Section("モデルの割り当て")
                    routes.keys().forEach { role ->
                        val route = routes.optJSONObject(role)
                        val model = route?.optJSONObject("route")
                        ItemRow(role, model?.label("model", "pool_id"), route?.label("source"))
                    }
                }
            }
            if (editable) {
                Button({ editing = true }, enabled = online && !action.busy) { Text("役割を編集") }
                Choices {
                    listOf("active", "paused", "retired").filter { it != agent.label("state") }.forEach {
                        TextButton({ state = it }, enabled = online && !action.busy) { Text(agentStates.getValue(it) + "にする") }
                    }
                }
            }
            TextButton({ open("board") }) { Text("カンバンへ") }
            if (history.size > 1) Section("以前の版")
            history.drop(1).forEach { past ->
                ItemRow("第" + past.optInt("version") + "版", past.label("mission"), stamp(past.stringOrNull("created_at")))
            }
        }
    }
    if (state.isNotEmpty()) {
        val desired = state
        Confirm("状態を変更", agent.label("display_name") + " を" + agentStates[desired] + "にします。", "変更", { state = "" }) {
            action.run {
                if (!canManage(client)) throw RequestError(403)
                client.send("PATCH", path + "/state", JSONObject().put("state", desired).put("expected_state", agent.required("state")))
                close()
            }
        }
    }
}

private val agentFields = listOf("mission" to "役割", "responsibility_summary" to "担当範囲", "operational_instructions" to "作業の進め方")

@Composable
private fun AgentEditor(client: MobileClient, agent: JSONObject, previous: JSONObject?, finished: () -> Unit) {
    val fields = remember(previous) { mutableStateMapOf<String, String>().apply {
        agentFields.forEach { (key, _) -> this[key] = previous?.label(key).orEmpty() }
    } }
    val action = rememberAction(client, agent)
    var name by remember { mutableStateOf(previous?.label("display_name") ?: agent.label("display_name")) }
    val version = (previous?.optInt("version") ?: 0) + 1
    val requestKey = remember(name, fields.toMap()) { UUID.randomUUID().toString() }
    Sheet {
        Section("第" + version + "版を作成")
        TextFieldLine("表示名", name, { name = it }, enabled = !action.busy)
        agentFields.forEach { (key, title) ->
            TextFieldLine(title, fields[key].orEmpty(), { fields[key] = it }, lines = 3, enabled = !action.busy)
        }
        ActionStatus(action)
        Button({
            action.run {
                if (!canManage(client)) throw RequestError(403)
                val payload = JSONObject().put("version", version).put("display_name", name)
                    .put("idempotency_key", requestKey)
                fields.forEach { (key, value) -> payload.put(key, value) }
                val saved = client.send("POST", AGENTS + "/" + segment(agent.required("id")) + "/revisions", payload)
                    .obj().getJSONObject("revision")
                if (saved.required("agent_id") != agent.required("id") || saved.optInt("version") != version) throw ProtocolError()
                finished()
            }
        }, enabled = !action.busy && name.isNotBlank()) { Text("この版を保存") }
    }
}
