package com.aoitalk.mobile

import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import org.json.JSONObject
import java.time.LocalDate
import java.time.LocalDateTime
import java.util.UUID

internal fun isSeries(row: JSONObject): Boolean =
    !row.isNull("recurrence_rule") || !row.isNull("recurrence_rrule") ||
        row.optBoolean("has_recurrence") || !row.isNull("recurrence") ||
        row.stringOrNull("effective_status") == "waiting_next_occurrence"

/** Use the wall clock supplied by the server, never the host timezone for a date-only value. */
internal fun calendarIncludes(row: JSONObject, day: LocalDate): Boolean {
    val first = dateOf(row) ?: return false
    val end = row.stringOrNull("end_at")
    val until = end?.let { runCatching { LocalDate.parse(it.take(10)) }.getOrNull() } ?: first
    if (first == day) return true
    if (day < first || day > until) return false
    if (day == until && !row.optBoolean("all_day") && end != null &&
        runCatching { LocalDateTime.parse(end.replace(' ', 'T')).toLocalTime().toNanoOfDay() }.getOrNull() == 0L
    ) return false
    return true
}

internal fun cancellable(row: JSONObject, taskId: String): Boolean {
    val kind = row.stringOrNull("source_kind") ?: return false
    return row.opt("can_cancel_occurrence") == true && row.stringOrNull("task_id") == taskId &&
        row.stringOrNull("updated_at") != null && row.stringOrNull("start_at") != null &&
        row.stringOrNull("id") != null && row.isNull("deleted_at") &&
        (kind == "recurrence" || kind.startsWith("ro:") || kind.startsWith("recurrence_override:"))
}

internal fun seriesWriter(project: JSONObject, expected: String, user: String, role: String): Boolean {
    if (project.stringOrNull("id") != expected || !project.isNull("deleted_at")) return false
    val member = project.optJSONObject("membership")
    if (role != "admin" && project.stringOrNull("owner_id") != user &&
        member?.stringOrNull("user_id") != user) return false
    return granted(project, user, role, "write")
}

internal fun cancellationPayload(row: JSONObject, id: String, future: Boolean): JSONObject {
    if (!cancellable(row, id)) throw ProtocolError()
    return JSONObject().put("task_id", id).put("mode", if (future) "future" else "single")
        .put("original_start_at", row.stringOrNull("original_start_at") ?: row.text("start_at"))
        .put("expected_updated_at", row.text("updated_at"))
}

internal fun cancellationIds(result: JSONObject, body: JSONObject, target: String): Set<String> {
    if (result.stringOrNull("task_id") != body.text("task_id") || result.stringOrNull("occurrence_id") != target ||
        result.stringOrNull("mode") != body.text("mode")) throw ProtocolError()
    val ids = result.optJSONArray("affected_occurrence_ids") ?: throw ProtocolError()
    val affected = buildSet {
        for (i in 0 until ids.length()) {
            val value = ids.opt(i) as? String ?: throw ProtocolError()
            if (runCatching { UUID.fromString(value).toString() }.getOrNull() != value) throw ProtocolError()
            add(value)
        }
    }
    if (target !in affected) throw ProtocolError()
    return affected
}

@Composable
internal fun CancelOccurrenceDialog(
    client: MobileClient,
    task: JSONObject,
    row: JSONObject,
    state: Action,
    onDismiss: () -> Unit,
    onCancelled: (String) -> Unit,
) {
    val taskId = task.text("id")
    var future by remember { mutableStateOf(false) }
    val anchor = row.stringOrNull("original_start_at") ?: row.text("start_at")
    AlertDialog(
        onDismissRequest = { if (!state.busy) onDismiss() },
        title = { Text("繰り返し予定のスキップ") },
        text = {
            Column {
                Text(task.text("title"))
                Text(dateLabel(row.stringOrNull("start_at")) + " の繰り返し回")
                for ((value, label) in listOf(false to "この回だけスキップ", true to "この回以降をスキップ")) {
                    Row(Modifier.fillMaxWidth().heightIn(min = 48.dp)
                        .selectable(value == future, enabled = !state.busy, role = Role.RadioButton,
                            onClick = { future = value }),
                        verticalAlignment = Alignment.CenterVertically) {
                        RadioButton(selected = value == future, onClick = null, enabled = !state.busy)
                        Text(label)
                    }
                }
                if (future) Text("移動前の " + dateLabel(anchor) + " 以降の繰り返し回をスキップします。")
                Text("タスク本体と記録した作業時間は削除されません。")
                ActionStatus(state)
            }
        },
        confirmButton = {
            TextButton({
                val payload = cancellationPayload(row, taskId, future)
                state.run {
                    try {
                        client.send("POST", "/api/task-occurrences/" + segment(row.text("id")) + "/cancel", payload)
                        onDismiss()
                        onCancelled("繰り返し予定をスキップしました。")
                    } catch (error: RequestError) {
                        state.message = when (error.status) {
                            404, 405 -> "このサーバーで予定を変更できません。再取得してください。"
                            409 -> "予定が変更されたか、初回からのスキップです。系列全体の削除はメニューから確認してください。"
                            else -> failureMessage(error)
                        }
                    } catch (_: java.io.IOException) {
                        state.message = "結果を確認できません。再送する前に予定を再取得してください。"
                    }
                }
            }, enabled = !state.busy) { Text(if (future) "この回以降をスキップ" else "この回だけスキップ") }
        },
        dismissButton = { TextButton(onClick = onDismiss, enabled = !state.busy) { Text("キャンセル") } },
    )
}

@Composable
internal fun CancelSeriesSlot(
    client: MobileClient, task: JSONObject, row: JSONObject, state: Action, changed: (String) -> Unit,
) {
    val user = client.userId
    val taskId = task.text("id")
    val projectId = task.stringOrNull("project_id") ?: return
    if (!cancellable(row, taskId) || row.stringOrNull("project_id") != projectId) return
    val online by client.online.collectAsStateWithLifecycle()
    val revision by client.permissionRevision.collectAsStateWithLifecycle()
    val initialRevision = remember(client.scope, projectId, row) { revision }
    if (!online || revision != initialRevision) return
    Load(client.scope, projectId, initialRevision, fetch = {
        val project = client.get("/api/projects/" + segment(projectId))
        !project.offline && seriesWriter(project.obj(), projectId, user, client.role)
    }) { allowed ->
        if (!allowed) return@Load
        var dialog by remember(row) { mutableStateOf(false) }
        TextButton({ dialog = true }, enabled = !state.busy) { Text("この回の予定をスキップ") }
        if (dialog) {
            CancelOccurrenceDialog(client, task, row, state, { dialog = false }, changed)
        }
    }
}
