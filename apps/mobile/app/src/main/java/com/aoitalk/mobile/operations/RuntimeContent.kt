package com.aoitalk.mobile.operations

import androidx.activity.compose.BackHandler
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.aoitalk.mobile.*
import org.json.JSONArray
import org.json.JSONObject
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.text.selection.SelectionContainer

internal fun prepareInput(
    fields: List<JSONObject>, values: Map<String, String>, checks: Map<String, Boolean>,
    fileIds: Map<String, String>,
): JSONObject {
    val result = JSONObject()
    for (field in fields) {
        val name = field.required("name")
        val text = values[name].orEmpty()
        val value: Any? = when (field.required("kind")) {
            "switch" -> checks[name] ?: false
            "number" -> text.takeIf(String::isNotBlank)?.let { source ->
                source.toLongOrNull() ?: source.toDoubleOrNull()?.takeIf { it.isFinite() }
                    ?: throw ProtocolError()
            }
            "select" -> text.takeIf(String::isNotBlank)?.also { selected ->
                if (field.fieldOptions().none { it.first == selected }) throw ProtocolError()
            }
            "file" -> fileIds[name]?.let { id ->
                if (id.isBlank() || '/' in id || '\\' in id || ':' in id) throw ProtocolError()
                JSONObject().put("file_id", id)
            }
            "text" -> text.takeIf(String::isNotBlank)
            else -> throw ProtocolError()
        }
        if (value != null) result.put(name, value)
        else if (field.opt("required") == true) throw ProtocolError()
    }
    return result
}

@Composable
private fun Form(
    client: MobileClient, app: AppRef, fields: List<JSONObject>, id: String,
    title: String, enabled: Boolean, run: (String, JSONObject) -> Unit,
) {
    val values = remember { mutableStateMapOf<String, String>() }
    val checks = remember { mutableStateMapOf<String, Boolean>() }
    val files = remember { mutableStateMapOf<String, String>() }
    val filenames = remember { mutableStateMapOf<String, String>() }
    var selecting by remember { mutableStateOf<String?>(null) }
    val upload = rememberAction(app, id)
    val picker = rememberLauncherForActivityResult(ActivityResultContracts.OpenDocument()) { uri ->
        val name = selecting
        selecting = null
        if (uri != null && name != null && enabled) upload.run {
            app.checkScope(client)
            val result = client.upload(app.path + "/actions/" + segment(id) + "/files", uri, "file", query = app.query).obj()
            if (result.required("direction") != "input") throw ProtocolError()
            files[name] = result.required("id")
            filenames[name] = result.required("filename")
        }
    }
    val canEdit = enabled && !upload.busy && selecting == null
    for (field in fields) key(field.required("name")) {
        val name = field.required("name")
        val label = field.required("label") + if (field.opt("required") == true) "（必須）" else ""
        when (field.label("kind")) {
            "select" -> if (canEdit) {
                OptionPicker(label, values[name].orEmpty(), field.fieldOptions()) { values[name] = it }
            } else Text(label + "　" + values[name].orEmpty())
            "switch" -> ToggleLine(label, checks[name] == true, canEdit) { checks[name] = it }
            "file" -> {
                OutlinedButton({
                    selecting = name
                    picker.launch(arrayOf("*/*"))
                }, enabled = canEdit) { Text(label + "　" + (filenames[name] ?: "ファイルを選択")) }
                if (name in files) TextButton({ files.remove(name); filenames.remove(name) }, enabled = canEdit) {
                    Text("選択を解除")
                }
            }
            else -> TextFieldLine(label, values[name].orEmpty(), { values[name] = it }, enabled = canEdit)
        }
    }
    ActionStatus(upload)
    val input = runCatching { prepareInput(fields, values, checks, files) }.getOrNull()
    if (input == null && canEdit) Notice("必須項目と数値の入力を確認してください。")
    Button({ input?.let { run(id, it) } }, enabled = canEdit && input != null) { Text(title) }
}

@Composable
internal fun RuntimeContent(
    client: MobileClient, runtime: Declaration, node: JSONObject, runs: List<JSONObject>,
    online: Boolean, blocked: Set<String>, run: (String, JSONObject) -> Unit,
) {
    val title = node.label("label", "text")
    val id = node.label("action_id")
    val action = runtime.actions[id]
    val label = title.ifBlank { action?.label("label") ?: "実行" }
    val snapshot = runs.firstOrNull {
        it.label("release_id") == runtime.releaseId && (id.isBlank() || it.label("action_id") == id)
    }
    val value = boundValue(node, snapshot)
    val enabled = online && runtime.permits(id) && id !in blocked
    when (val kind = node.label("kind")) {
        "stack", "card" -> {
            if (title.isNotBlank()) Section(title)
            node.rows("children").forEach { child ->
                key(child.label("id")) { RuntimeContent(client, runtime, child, runs, online, blocked, run) }
            }
        }
        "text" -> Text(node.label("text", "label").ifBlank { display(value) })
        "button" -> Button({ run(id, JSONObject()) }, enabled = enabled) { Text(label) }
        "form" -> Form(client, runtime.app, node.rows("fields"), id, label, enabled, run)
        "switch", "select" -> {
            val field = JSONObject().put("label", label).put("name", "value").put("kind", kind)
                .put("options", node.opt("options")).put("required", true)
            Form(client, runtime.app, listOf(field), id, "適用", enabled, run)
        }
        "file" -> {
            val result = value as? JSONObject
            val fileId = result?.stringOrNull("artifact_id") ?: result?.stringOrNull("file_id")
            val runId = snapshot?.stringOrNull("id")
            if (fileId != null && runId != null && online) {
                DownloadRunFile(client, runtime.app, runId, fileId, result?.label("filename").orEmpty().ifBlank { label })
            } else if (action != null) {
                val field = JSONObject().put("label", label).put("name", node.label("name").ifBlank { "file" })
                    .put("kind", "file").put("required", true)
                Form(client, runtime.app, listOf(field), id, "実行", enabled, run)
            } else Text(title.ifBlank { "出力ファイル" })
        }
        "progress" -> {
            if (title.isNotBlank()) Text(title)
            val raw = (value as? Number)?.toFloat()
            if (raw != null && raw.isFinite()) {
                val fraction = (if (raw > 1f) raw / 100 else raw).coerceIn(0f, 1f)
                LinearProgressIndicator(progress = { fraction }, modifier = Modifier.fillMaxWidth())
                Text((fraction * 100).toInt().toString() + "%")
            } else Text("進捗は未報告です。")
        }
        "table", "list" -> {
            if (title.isNotBlank()) Section(title)
            val entries = value as? JSONArray
            val columns = node.optionalRows("columns")
            if (entries == null || entries.length() == 0) Text("表示する項目がありません。")
            else for (i in 0 until entries.length()) {
                val item = entries.opt(i)
                val output = if (item is JSONObject && columns.isNotEmpty()) columns.joinToString("\n") {
                    it.label("label") + "　" + display(item.opt(it.label("name")))
                } else display(item)
                SelectionContainer { Text(output) }
                HorizontalDivider()
            }
        }
        else -> {
            if (title.isNotBlank()) Section(title)
            SelectionContainer { Text(display(value).ifBlank { "実行結果はまだありません。" }) }
        }
    }
    if (id.isNotEmpty() && !enabled) {
        when {
            id in blocked -> Notice("実行中または受付確認中")
            action?.opt("available") != true -> Notice(action?.stringOrNull("unavailable_reason") ?: "この操作は利用できません。")
        }
    }
}
