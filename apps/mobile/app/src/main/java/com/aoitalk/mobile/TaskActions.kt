package com.aoitalk.mobile

import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.style.TextDecoration
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import java.time.Instant
import org.json.JSONObject

@Composable
internal fun TaskLinks(client: MobileClient, task: JSONObject, path: String, action: Action) {
    require(path == "/api/tasks/" + segment(task.text("id")))
    var link by rememberSaveable(path) { mutableStateOf("") }
    var remove by remember { mutableStateOf<String?>(null) }
    val upload = rememberLauncherForActivityResult(ActivityResultContracts.OpenDocument()) { file ->
        if (file != null) action.run {
            client.upload("$path/attachments", file, "file")
            action.refresh("添付しました。")
        }
    }
    var downloadPath by rememberSaveable(path) { mutableStateOf<String?>(null) }
    val download = rememberLauncherForActivityResult(ActivityResultContracts.CreateDocument("*/*")) { file ->
        val source = downloadPath
        if (file != null && source != null) action.run {
            client.download(source, file)
            action.message = "ファイルを保存しました。"
        }
    }
    remove?.let { id ->
        Confirm("参照を解除しますか？", "解除", { remove = null }) {
            action.run {
                client.send("DELETE", "$path/references/" + segment(id))
                action.refresh()
            }
        }
    }
    OutlinedButton({ upload.launch(arrayOf("*/*")) }, enabled = !action.busy) { Text("添付ファイルを選択") }
    Load(path, action.revision, fetch = {
        client.get("$path/attachments", cache = true).array().objects()
    }) { attachments ->
        if (attachments.isEmpty()) {
            Text("添付ファイルはありません", style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant)
        }
        attachments.forEach { file ->
            val name = file.label("filename", "file_name", "name").ifBlank { "ファイル" }
            ItemRow(name, "タップして端末に保存") {
                downloadPath = "$path/attachments/" + segment(file.text("id"))
                download.launch(name)
            }
        }
    }
    Load(path, action.revision, fetch = { client.get("$path/references", cache = true) }) { reply ->
        OfflineHint(reply.offline)
        val refs = reply.array().objects()
        if (refs.isEmpty()) {
            Text("関連参照はありません", style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant)
        }
        refs.forEach {
            val url = it.label("target_url", "target_path", "target_id")
            Column(Modifier.fillMaxWidth()) {
                ItemRow(it.label("display_name").ifBlank { url }, url, it.label("reference_type"))
                if (it.stringOrNull("relation_type") != "source") {
                    TextButton({ remove = it.text("id") }, enabled = !action.busy) { Text("参照を解除") }
                }
            }
        }
    }
    TextFieldLine("関連 URL（https://〜）", link, { link = it }, enabled = !action.busy)
    Button({
        action.run {
            client.send("POST", "$path/references", JSONObject().put("reference_type", "url")
                .put("relation_type", "related").put("target_url", link.trim()))
            link = ""
            action.refresh()
        }
    }, enabled = !action.busy && link.trim().startsWith("https://")) { Text("参照を追加") }
}

@Composable
internal fun TimeLog(client: MobileClient, taskId: String, action: Action) {
    val online by client.online.collectAsStateWithLifecycle()
    val permission by client.permissionRevision.collectAsStateWithLifecycle()
    var revision by remember(taskId) { mutableIntStateOf(0) }
    var note by rememberSaveable(taskId) { mutableStateOf("") }
    var selected by remember(taskId, permission) { mutableStateOf<JSONObject?>(null) }
    var manual by remember(taskId, permission) { mutableStateOf(false) }
    var remove by remember { mutableStateOf(false) }
    var switching by remember(taskId, permission) { mutableStateOf<JSONObject?>(null) }
    var now by remember(taskId) { mutableStateOf(Instant.now()) }
    fun reload() {
        selected = null
        manual = false
        revision++
    }
    Load(client.scope, taskId, revision, action.revision, fetch = {
        val generation = client.permissionRevision.value
        val entries = client.get("/api/time-entries", mapOf("task_id" to taskId)).array().objects().filter {
            it.stringOrNull("task_id") == taskId && it.stringOrNull("user_id") == client.userId && it.isNull("deleted_at")
        }
        entries to generation
    }) { (entries, generation) ->
        if (permission != generation) {
            TextButton({ reload() }) { Text("作業記録を再取得") }
            return@Load
        }
        val running = entries.firstOrNull { it.isNull("ended_at") }
        val enabled = !action.busy && online
        LaunchedEffect(running) {
            now = Instant.now()
            while (running != null) {
                kotlinx.coroutines.delay(1000)
                now = Instant.now()
            }
        }
        fun toggle(confirmed: JSONObject? = null) {
            if (!enabled || switching != null) return
            action.run {
                val current = when (val active = client.get("/api/time-entries/active").value) {
                    is JSONObject -> active
                    JSONObject.NULL -> null
                    else -> throw ProtocolError()
                }
                if (client.permissionRevision.value != generation ||
                    current != null && current.stringOrNull("user_id") != client.userId) throw RequestError(409)
                if (running == null) {
                    if (current != null && current.stringOrNull("task_id") == taskId) {
                        reload()
                        return@run
                    }
                    if (current != null && current.text("id") != confirmed?.stringOrNull("id")) {
                        switching = current
                        return@run
                    }
                    client.send("POST", "/api/time-entries/start", JSONObject().put("task_id", taskId)
                        .put("source", "mobile").put("note", note))
                } else {
                    if (current?.stringOrNull("id") != running.text("id")) {
                        reload()
                        return@run
                    }
                    client.send("POST", "/api/time-entries/stop", JSONObject().put("time_entry_id", running.text("id")))
                }
                note = ""
                reload()
            }
        }
        switching?.let { previous ->
            Confirm("「" + previous.label("task_title") + "」の計測を停止して切り替えますか？", "切り替える",
                { switching = null }, { toggle(previous) })
        }
        val record = selected
        if (record != null || manual) {
            MobileTimeFields(record, action.busy, online, close = { selected = null; manual = false }, save = { values ->
                action.run {
                    if (client.permissionRevision.value != generation) throw RequestError(409)
                    if (record == null) {
                        client.send("POST", "/api/time-entries/log", values.put("task_id", taskId).put("source", "mobile"))
                    } else {
                        val path = "/api/time-entries/" + segment(record.text("id"))
                        client.send("PATCH", path, values)
                    }
                    reload()
                }
            }, remove = if (record == null) null else ({ remove = true }))
            if (remove && record != null) Confirm("作業時間を削除しますか？", "削除", { remove = false }) {
                action.run {
                    if (client.permissionRevision.value != generation) throw RequestError(409)
                    val path = "/api/time-entries/" + segment(record.text("id"))
                    client.send("DELETE", path)
                    reload()
                }
            }
        } else {
            val total = entries.sumOf { elapsedSeconds(it, now) }
            Text("合計　" + timerClock(total) + "　·　" + entries.size + "件", style = MaterialTheme.typography.titleSmall)
            if (running == null) TextFieldLine("作業メモ", note, { note = it }, enabled = !action.busy)
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                Button({ toggle() }, enabled = enabled) {
                    Text(if (running == null) "計測を開始" else "計測を停止　" + timerClock(elapsedSeconds(running, now)))
                }
                TextButton({ manual = true }, enabled = enabled) { Text("手動入力") }
            }
            entries.forEach { row ->
                ItemRow(timerInput(timerInstant(row.stringOrNull("started_at"))) + " 〜 " +
                    (timerInput(timerInstant(row.stringOrNull("ended_at"))).ifEmpty { "計測中" }),
                    row.stringOrNull("note"), timerClock(elapsedSeconds(row, now))) {
                    if (!action.busy) selected = row
                }
            }
        }
    }
}

internal suspend fun saveRecurrenceRule(
    client: MobileClient,
    path: String,
    existing: JSONObject?,
    config: TaskRecurrenceConfig?,
): JSONObject? {
    val endpoint = "$path/recurrence"
    if (config == null || config.rrule.isBlank()) {
        if (existing != null) client.send("DELETE", endpoint)
        return null
    }
    val body = JSONObject()
    if (existing != null && existing.has("horizon_days")) {
        body.put("horizon_days", existing.get("horizon_days"))
    }
    body.put("rrule", config.rrule)
        .put("trigger_status", config.triggerStatus)
        .put("reset_status_to", config.resetStatusTo)
        .put("create_new", config.createNew)
        .put("recur_forever", config.recurForever)
        .put("end_count", if (!config.recurForever && config.endCount != null) config.endCount else JSONObject.NULL)
        .put(
            "end_date",
            if (!config.recurForever && !config.endDate.isNullOrBlank()) {
                val raw = config.endDate.trim()
                if (raw.length == 10) "${raw}T23:59:59" else raw
            } else {
                JSONObject.NULL
            },
        )
        .put("skip_weekend", config.skipWeekend)
        .put("skip_holiday", config.skipHoliday)
        .put("skip_mode", config.skipMode)
        .put("timezone", config.timezone.ifBlank { java.time.ZoneId.systemDefault().id })
    client.send("PUT", endpoint, body)
    return body
}

@Composable
internal fun Assignment(client: MobileClient, path: String, taskId: String, action: Action) {
    var revoke by remember { mutableStateOf<JSONObject?>(null) }
    revoke?.let { row ->
        Confirm("担当を解除しますか？", "解除", { revoke = null }) {
            action.run {
                client.send("POST", "/api/agents/" + segment(row.text("agent_id")) +
                    "/task-assignments/" + segment(row.text("id")) + "/revoke", JSONObject())
                action.refresh()
            }
        }
    }
    Load(path, action.revision, fetch = { client.get("$path/agent-assignees", cache = true) }) { reply ->
        val data = reply.obj()
        val canManage = !reply.offline && data.opt("task_id") == taskId && data.opt("can_manage") == true
        OfflineHint(reply.offline)
        val assignments = data.rows("assignments")
        if (assignments.isEmpty()) {
            Text("担当エージェントはいません", style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant)
        }
        assignments.forEach { row ->
            ItemRow(row.label("display_name"), row.label("assignment_role"), row.label("state"))
            if (canManage && row.stringOrNull("state") == "active") {
                TextButton({ revoke = row }, enabled = !action.busy) { Text("担当を解除") }
            }
        }
        if (data.optBoolean("truncated")) Notice("一部の担当者のみ表示しています。")
        if (canManage) {
            Load(path, fetch = { client.get("/api/agents").rows("agents") }) { choices ->
                var target by remember { mutableStateOf("") }
                OptionPicker("担当", target, choices.map { it.text("id") to it.label("display_name", "name") }) {
                    target = it
                }
                Button({
                    action.run {
                        client.send("POST", "/api/agents/" + segment(target) + "/task-assignments",
                            JSONObject().put("task_id", taskId).put("assignment_role", "owner"))
                        action.refresh()
                    }
                }, enabled = target.isNotBlank() && !action.busy) { Text("担当を追加") }
            }
        }
    }
}

@Composable
internal fun TaskChildren(
    sync: SyncEngine,
    task: JSONObject,
    onSubtaskAdded: () -> Unit,
) {
    val optimisticTasks by sync.optimisticTasks.collectAsStateWithLifecycle()
    var title by rememberSaveable(task.text("id")) { mutableStateOf("") }
    val action = rememberAction(task.text("id"))
    val children = task.rows("subtasks")
    if (children.isEmpty()) {
        Text("サブタスクはありません", style = MaterialTheme.typography.bodySmall,
            color = MaterialTheme.colorScheme.onSurfaceVariant)
    }
    children.forEach { rawChild ->
        val childId = rawChild.text("id")
        val child = optimisticTasks[childId]?.let { mergeTaskOverlay(rawChild, it) } ?: rawChild
        val closed = child.label("effective_status", "status") in setOf("closed", "done", "completed")
        val childTitle = child.label("title").ifBlank { "無題" }
        val updatedAt = child.stringOrNull("updated_at")
        Row(
            Modifier.fillMaxWidth().padding(vertical = 2.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(4.dp),
        ) {
            Checkbox(
                checked = closed,
                onCheckedChange = { checked ->
                    if (updatedAt != null) {
                        val nextStatus = if (checked) "closed" else "open"
                        sync.optimisticUpdateTask(
                            taskId = childId,
                            baseTask = child,
                            apiPatch = JSONObject().put("status", nextStatus),
                            baseUpdatedAt = updatedAt,
                        )
                    }
                },
                enabled = updatedAt != null,
                modifier = Modifier.semantics { contentDescription = "${childTitle}を${if (closed) "未完了に戻す" else "完了にする"}" },
            )
            Column(Modifier.weight(1f)) {
                Text(
                    childTitle,
                    style = MaterialTheme.typography.bodyMedium,
                    textDecoration = if (closed) TextDecoration.LineThrough else TextDecoration.None,
                    maxLines = 2,
                    overflow = TextOverflow.Ellipsis,
                )
                child.label("description").takeIf { it.isNotBlank() }?.let {
                    Text(it, style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant, maxLines = 2, overflow = TextOverflow.Ellipsis)
                }
            }
        }
        HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant.copy(alpha = 0.5f))
    }
    Row(
        Modifier.fillMaxWidth(),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(6.dp),
    ) {
        OutlinedTextField(
            value = title,
            onValueChange = { title = it },
            modifier = Modifier.weight(1f),
            label = { Text("新しいサブタスク") },
            singleLine = true,
            enabled = !action.busy,
        )
        Button({
            val trimmed = title.trim()
            action.run {
                val payload = JSONObject().put("title", trimmed).put("project_id", task.text("project_id"))
                    .put("parent_task_id", task.text("id"))
                sync.change("create", java.util.UUID.randomUUID().toString(), payload)
                title = ""
                onSubtaskAdded()
            }
        }, enabled = title.isNotBlank() && !action.busy) { Text("追加") }
    }
    ActionStatus(action)
}
