package com.aoitalk.mobile.docs

import androidx.activity.compose.BackHandler
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.aoitalk.mobile.*
import org.json.JSONArray
import org.json.JSONObject
import java.time.LocalDate
import java.time.LocalDateTime

internal fun inputValue(row: JSONObject?): String {
    if (row == null) return ""
    val check = row.optJSONObject("value_json")?.opt("value")
    if (check is Boolean) return check.toString()
    val number = row.opt("value_number")
    if (number is Number) return number.toString()
    return row.label("target_node_id", "value_datetime", "value_text")
}

private fun JSONObject.fieldRow(id: String, fieldId: String) =
    list("field_values").firstOrNull { it.str("field_id") == fieldId && it.str("node_id") == id }

internal class FieldSession(
    val node: Node, val field: JSONObject, val required: Boolean, val before: JSONObject?, val access: Long,
)

@Composable
internal fun Properties(
    client: MobileClient, node: Node, readOnly: Boolean, show: (String) -> Unit,
    tagDraft: MutableState<String>, edit: (FieldSession) -> Unit, done: (String) -> Unit,
) {
    val path = nodeUrl(node.id)
    val action = rememberAction(node.id)
    var tagName by tagDraft
    var remove by remember { mutableStateOf<JSONObject?>(null) }
    var showUnset by remember(node.id) { mutableStateOf(false) }
    ActionStatus(action)
    Load(client, node.id, fetch = { client.get(path, cache = true) }) { response ->
        val info = response.obj()
        val locked = readOnly || response.offline
        OfflineHint(response.offline && !readOnly)
        LazyColumn(Modifier.fillMaxSize(), verticalArrangement = Arrangement.spacedBy(6.dp)) {
            item { Heading("タグ") }
            items(info.list("supertags")) { tag ->
                if (node.tag && !locked) ToolRow(tag.text("name"), "外す") { remove = tag }
                else ItemRow(tag.text("name"))
            }
            if (node.tag && !locked) item {
                TextFieldLine("タグ名", tagName, { tagName = it }, enabled = !action.busy)
                OutlinedButton({
                    action.run {
                        if (!client.send("POST", "$path/supertags", JSONObject().put("name", tagName.trim())).obj().getBoolean("ok")) {
                            throw ProtocolError()
                        }
                        tagName = ""
                        done("タグを付けました。")
                    }
                }, enabled = !action.busy && tagName.isNotBlank()) { Text("タグを作成・追加") }
            }
            item { Heading("属性") }
            val fields = info.list("fields").sortedBy { it.optDouble("sort_order", 0.0) }
            if (fields.isEmpty()) item { Notice("このページに属性はありません。") }
            // 未設定の属性は既定で隠す。値のあるものと必須だけを表示し、
            // 未設定は編集できる場合に限りトグルで展開する。
            fun requiredOf(f: JSONObject) = f.opt("required") == true || info.list("supertag_fields")
                .any { it.str("field_id") == f.text("id") && it.opt("required") == true }
            fun hasValue(f: JSONObject): Boolean {
                val row = info.fieldRow(node.id, f.text("id")) ?: return false
                if (row.stringOrNull("target_node_id") != null) return true
                val json = row.opt("value_json")
                if (json is JSONArray) return json.length() > 0
                return inputValue(row).isNotBlank()
            }
            val editableTypes = setOf(
                "text", "long_text", "email", "url", "checkbox", "number", "date", "options", "reference"
            )
            val unset = fields.filter { !hasValue(it) && !requiredOf(it) && it.str("field_type") in editableTypes }
            val canField = node.field && !locked
            if (canField && unset.isNotEmpty()) item {
                OutlinedButton({ showUnset = !showUnset }) {
                    Text(if (showUnset) "未設定の属性を隠す" else "未設定の属性を表示（${unset.size}）")
                }
            }
            val displayed = fields.filter {
                hasValue(it) || requiredOf(it) || (showUnset && canField && it in unset)
            }
            items(displayed) { f ->
                val row = info.fieldRow(node.id, f.text("id"))
                val reference = row?.stringOrNull("target_node_id")
                val value = when {
                    reference != null -> "参照先"
                    f.str("field_type") == "checkbox" -> when (inputValue(row)) {
                        "true" -> "はい"
                        "false" -> "いいえ"
                        else -> "未設定"
                    }
                    else -> inputValue(row).ifBlank { "未設定" }
                }
                Row(Modifier.fillMaxWidth().heightIn(min = 48.dp), verticalAlignment = Alignment.CenterVertically) {
                    Column(Modifier.weight(1f).padding(vertical = 4.dp)) {
                        Text(f.text("name"), style = MaterialTheme.typography.labelMedium, color = MaterialTheme.colorScheme.primary)
                        if (reference != null) TextButton({ show(reference) }) { Text("参照先を開く") }
                        else SelectionContainer { Text(value) }
                    }
                    if (canField && f.str("field_type") in editableTypes)
                        DocButton(f.text("name") + "を編集", DocIcon.Edit, !action.busy) {
                            edit(FieldSession(node, f, requiredOf(f), row, client.permissionRevision.value))
                        }
                }
                HorizontalDivider()
            }
            items(info.list("edges")) { edge ->
                val outgoing = edge.str("source_node_id") == node.id
                ItemRow(if (outgoing) "参照先" else "参照元", edge.str("relation_type")) {
                    show(edge.text(if (outgoing) "target_node_id" else "source_node_id"))
                }
            }
        }
        remove?.let { tag ->
            Confirm("「" + tag.text("name") + "」を外しますか？", "外す", { remove = null }) {
                action.run {
                    val suffix = segment(tag.text("id"))
                    if (!client.send("DELETE", "$path/supertags/$suffix").obj().getBoolean("ok")) throw ProtocolError()
                    done("タグを外しました。")
                }
            }
        }
    }
}

/** Pin the version at edit start, including a field with no value yet. */
internal class FieldUpdate(private val nodeId: String, private val fieldId: String, before: JSONObject?) {
    private val version = when {
        before == null -> "absent"
        before.opt("node_id") != nodeId || before.opt("field_id") != fieldId -> null
        else -> before.stringOrNull("updated_at")?.takeUnless { it.trim() == "absent" }
    }

    suspend fun save(client: MobileClient, value: Any) {
        val expected = version ?: throw RequestError(409)
        val reply = client.send(
            "PUT", nodeUrl(nodeId) + "/fields/" + segment(fieldId),
            JSONObject().put("value", value), expectedUpdatedAt = expected,
        )
        if (reply.obj().opt("ok") != true) throw ProtocolError()
    }
}

@Composable
internal fun FieldDialog(
    client: MobileClient, session: FieldSession, available: Boolean,
    changedState: (Boolean) -> Unit, close: () -> Unit, done: () -> Unit,
) {
    val node = session.node
    val field = session.field
    val before = session.before
    val required = session.required
    val action = rememberAction(field)
    var value by remember { mutableStateOf(inputValue(before)) }
    var search by remember { mutableStateOf("") }
    val type = field.text("field_type")
    val id = field.text("id")
    val update = remember(node.id, id) { FieldUpdate(node.id, id, before) }
    val options = field.optJSONObject("options_json")?.strings("values").orEmpty()
    val initial = before?.strings("value_json").orEmpty().ifEmpty { listOfNotNull(before?.stringOrNull("value_text")) }
    var selected by remember { mutableStateOf(initial) }
    val dirty = if (type == "options") selected != initial else value != inputValue(before)
    val protect = dirty || action.busy
    SideEffect { changedState(protect) }
    var discard by remember { mutableStateOf(false) }
    fun cancel() {
        if (!action.busy) {
            if (dirty) discard = true else close()
        }
    }
    BackHandler { cancel() }
    Column(Modifier.fillMaxSize().imePadding().padding(horizontal = 12.dp)) {
        Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
            TextButton(::cancel, enabled = !action.busy) { Text("キャンセル") }
            Text(field.text("name"), Modifier.weight(1f), maxLines = 1, overflow = TextOverflow.Ellipsis,
                style = MaterialTheme.typography.titleMedium)
            Button({
                val empty = if (type == "options") selected.isEmpty() else value.isEmpty()
                val payload: Any? = when {
                    empty -> JSONObject.NULL
                    type == "number" -> value.toDoubleOrNull()?.takeIf { it.isFinite() }
                    type == "checkbox" -> value.toBooleanStrictOrNull()
                    type == "options" -> JSONArray(selected)
                    type == "date" -> value.takeIf { runCatching { LocalDate.parse(it) }.isSuccess ||
                        runCatching { LocalDateTime.parse(it) }.isSuccess }
                    else -> value
                }
                if ((required && empty) || payload == null) {
                    action.message = "入力内容を確認してください。"
                    return@Button
                }
                action.run {
                    update.save(client, payload)
                    done()
                }
            }, enabled = available && !action.busy) { Text("保存") }
        }
        HorizontalDivider()
        ActionStatus(action)
        if (!available) Notice("接続またはアクセス権が変わりました。入力内容は保持しています。")
        LazyColumn(Modifier.fillMaxSize(), contentPadding = PaddingValues(vertical = 12.dp)) {
            item { Text(node.label(), style = MaterialTheme.typography.labelMedium, color = MaterialTheme.colorScheme.onSurfaceVariant) }
            when (type) {
                "checkbox" -> item {
                    OptionPicker("値", value, listOf("" to "未設定", "true" to "はい", "false" to "いいえ")) { value = it }
                }
                "options" -> items((options + initial).distinct()) { option ->
                    Row {
                        Checkbox(option in selected, { checked ->
                            selected = if (checked) selected + option else selected - option
                        })
                        Text(option)
                    }
                }
                "reference" -> item {
                    TextFieldLine("参照先の検索", search, { search = it })
                    if (search.isNotBlank()) Load(search, fetch = {
                        kotlinx.coroutines.delay(240)
                        client.findDocs(search, node.project, 10)
                    }) { optionsPage ->
                        optionsPage.items.forEach { hit ->
                            ItemRow(hit.text("title"), status = if (hit.text("id") == value) "選択中" else null) {
                                value = hit.text("id")
                            }
                        }
                    }
                    if (value.isNotBlank()) TextButton({ value = "" }) { Text("参照を外す") }
                }
                else -> item { TextFieldLine(if (type == "date") "日付（YYYY-MM-DD）" else "値",
                    value, { value = it }, if (type == "long_text") 5 else 1) }
            }
        }
    }
    if (discard) Confirm("未保存の入力を破棄しますか？", "破棄", { discard = false }, close)
}

@Composable
internal fun Revisions(client: MobileClient, node: Node, project: String?, edit: (Editor) -> Unit) {
    Load(node.id, project, fetch = {
        val query = buildMap {
            put("limit", "30")
            if (project != null) put("project_id", project)
        }
        client.get(nodeUrl(node.id) + "/revisions", query).obj().list("revisions")
    }) { rows ->
        LazyColumn {
            if (rows.isEmpty()) item { Notice("表示できる履歴はありません。") }
            items(rows) { row ->
                Column(Modifier.fillMaxWidth().padding(vertical = 8.dp)) {
                    Text(dateLabel(row.stringOrNull("created_at")) + " " + row.str("action"),
                        style = MaterialTheme.typography.labelMedium)
                    SelectionContainer { Text(row.str("title")) }
                    (row.opt("content") as? String)?.let { SelectionContainer { Text(it) } }
                    if (node.edit && row.str("title").isNotBlank() && (!node.typed || row.opt("content") is String)) {
                        TextButton({ edit(Editor("update", node = node, original = row)) }) { Text("この版をもとに編集") }
                    }
                    HorizontalDivider()
                }
            }
        }
    }
}

@Composable
internal fun Download(client: MobileClient, path: String, name: String, mime: String) {
    val action = rememberAction(path)
    val picker = rememberLauncherForActivityResult(ActivityResultContracts.CreateDocument(mime)) { uri ->
        if (uri != null) action.run {
            client.download(path, uri)
            action.message = "端末に保存しました。"
        }
    }
    TextButton({ picker.launch(name) }, enabled = !action.busy) { Text("端末に保存") }
    ActionStatus(action)
}

@Composable
internal fun Attachments(client: MobileClient, node: Node) {
    MediaGate(client) { AttachmentList(client, node) }
}

@Composable
private fun AttachmentList(client: MobileClient, node: Node) {
    Load(node.id, fetch = { client.mediaPage(nodeUrl(node.id) + "/attachments", emptyMap(), listKey = "attachments").obj().list("attachments") }) { files ->
        LazyColumn {
            if (files.isEmpty()) item { Notice("添付ファイルはありません。") }
            items(files, key = { it.text("id") }) { row ->
                val name = row.text("file_name")
                Text(name)
                if (row.str("node_id") == node.id && row.optLong("size_bytes", 0) > 0) {
                    OriginalActions(client, docOriginal(row), name, row.text("mime_type"))
                } else Download(client, "$DOCS/attachments/" + segment(row.text("id")), name, row.text("mime_type"))
                HorizontalDivider()
            }
        }
    }
}
