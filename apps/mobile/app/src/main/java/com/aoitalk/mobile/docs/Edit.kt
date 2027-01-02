package com.aoitalk.mobile.docs

import androidx.activity.compose.BackHandler
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.window.Dialog
import androidx.compose.ui.window.DialogProperties
import com.aoitalk.mobile.*
import kotlinx.coroutines.delay
import kotlinx.coroutines.CancellationException
import java.io.IOException
import org.json.JSONObject

internal data class Editor(
    val action: String,
    val node: Node? = null,
    val parent: Node? = null,
    val original: JSONObject? = null,
    val offline: Boolean = false,
    val id: String = node?.id ?: newId(),
)

private val formats = listOf("paragraph" to "段落", "heading_2" to "見出し",
    "markdown" to "Markdown", "code" to "コード", "blank" to "空行")

@Composable
internal fun EditDialog(
    client: MobileClient, editor: Editor, offline: Boolean, project: String?,
    close: () -> Unit, changedState: (Boolean) -> Unit, context: DocsBranch?,
    saved: (Mutation, Boolean) -> Unit,
) {
    val node = editor.node
    val action = rememberAction(editor)
    var title by rememberSaveable { mutableStateOf(editor.original?.str("title") ?: node?.title.orEmpty()) }
    var content by rememberSaveable {
        mutableStateOf((editor.original?.opt("content") as? String) ?: node?.content.orEmpty())
    }
    var description by rememberSaveable { mutableStateOf(node?.description.orEmpty()) }
    var format by rememberSaveable { mutableStateOf(if (node?.typed == true) node.block else "paragraph") }
    var target by remember { mutableStateOf<DocsBranch?>(null) }
    var keep by rememberSaveable { mutableStateOf(false) }
    var discard by remember { mutableStateOf(false) }
    var changed by rememberSaveable { mutableStateOf(false) }
    var uncertain by rememberSaveable { mutableStateOf(false) }
    val deleting = editor.action == "delete" || editor.action == "archive"
    val move = editor.action == "move"
    val blank = format == "blank"
    fun cancel() {
        if (action.busy) return
        if (changed) discard = true else close()
    }
    val caption = when (editor.action) {
        "delete", "archive" -> "完全に削除"
        "move" -> "移動"
        "create" -> if (editor.parent == null) "新しいページ" else "段落を追加"
        else -> if (editor.original != null) "履歴をもとに編集" else "内容を編集"
    }
    val queue = offline || target?.offline == true
    val dirty = changed || action.busy || uncertain
    SideEffect { changedState(dirty) }
    val form: @Composable () -> Unit = {
        Column(Modifier.fillMaxWidth().imePadding().padding(horizontal = if (deleting) 0.dp else 12.dp)) {
            Row(Modifier.fillMaxWidth().padding(vertical = 4.dp), verticalAlignment = Alignment.CenterVertically) {
                TextButton(::cancel, enabled = !action.busy) { Text("キャンセル") }
                Text(caption, Modifier.weight(1f), maxLines = 1, overflow = TextOverflow.Ellipsis,
                    style = MaterialTheme.typography.titleSmall)
                Button({
                    if (!deleting && !move && !blank) {
                        if (!titleValid(title)) {
                            action.message = "タイトルは1行で、1〜20,000文字以内にしてください。"
                            return@Button
                        }
                        if (title != node?.title && (Regex("""^\s*(?:#{1,6}|[-*+])\s""").containsMatchIn(title) ||
                                Regex("""\[\[(?!(?:file|node):)[^\]]+]]""").containsMatchIn(title))) {
                            action.message = "見出しの記号や未解決の参照を取り除いてください。"
                            return@Button
                        }
                        if (description.codePointCount(0, description.length) > 200_000) {
                            action.message = "説明は200,000文字以内にしてください。"
                            return@Button
                        }
                    }
                    action.run {
                        val payload = when (editor.action) {
                            "create" -> newData(editor.id, editor.parent, format, title, content, description)
                            "update" -> editData(requireNotNull(node), title, content, description)
                            "move" -> {
                                val selected = requireNotNull(target)
                                require(selected.accepts(requireNotNull(node)))
                                JSONObject().put("new_parent_id", requireNotNull(selected.parent).id)
                                    .put("leave_reference", !queue && keep)
                            }
                            "delete", "archive" -> JSONObject()
                            else -> throw ProtocolError()
                        }
                        if (editor.action == "update" && payload.length() == 0) {
                            action.message = "変更はありません。"
                            return@run
                        }
                        val change = Mutation(editor.action, editor.id, payload, node?.updated)
                        val sent = try {
                            client.commit(change, queue)
                        } catch (cancelled: CancellationException) {
                            throw cancelled
                        } catch (failure: Exception) {
                            // A timed-out POST must not turn into a queued duplicate
                            // just because the connection indicator switched offline.
                            uncertain = !queue && (failure is IOException || failure is ProtocolError ||
                                failure is RequestError && failure.status >= 500)
                            throw failure
                        }
                        saved(change, sent)
                    }
                }, enabled = !action.busy && !uncertain && (!move || target?.accepts(requireNotNull(node)) == true)) {
                    Text(when {
                        queue -> "端末に保存"
                        deleting -> "下の階層も完全に削除"
                        move -> "ここに移動"
                        else -> "保存"
                    })
                }
            }
            HorizontalDivider()
            Column(Modifier.fillMaxWidth().verticalScroll(rememberScrollState()).padding(vertical = 8.dp),
                verticalArrangement = Arrangement.spacedBy(8.dp)) {
                ActionStatus(action)
                if (uncertain) Notice("サーバーの処理結果が未確定です。")
                val current = context?.parent
                if (!deleting && current != null && node?.id != current.id) {
                    Text(current.label(), style = MaterialTheme.typography.titleSmall,
                        maxLines = 2, overflow = TextOverflow.Ellipsis)
                }
                if (deleting) {
                    Text("「" + node?.title.orEmpty() + "」と下の階層を完全に削除します。元に戻せません。")
                } else if (move && node != null) {
                    MoveTarget(client, node, project, !action.busy, target) { target = it }
                    if (!offline && target?.offline == false) Row {
                        Checkbox(keep, { keep = it }, enabled = !action.busy)
                        Text("元の場所に参照を残す")
                    }
                } else {
                    if (editor.parent != null) OptionPicker("形式", format, formats) {
                        if (!action.busy) {
                            if ((it == "blank" && (title.isNotEmpty() || description.isNotEmpty())) ||
                                (it !in setOf("markdown", "code") && content.isNotEmpty())) {
                                action.message = "この形式で保存できない入力があります。"
                            } else {
                                format = it
                                changed = true
                                action.message = null
                            }
                        }
                    }
                    if (!blank) {
                        val focus = remember { FocusRequester() }
                        val typed = format == "code" || format == "markdown"
                        OutlinedTextField(
                            value = title, onValueChange = { title = it; changed = true },
                            modifier = Modifier.fillMaxWidth().focusRequester(focus),
                            label = { Text(if (typed) "ラベル" else if (editor.parent != null) "段落" else "タイトル") },
                            textStyle = if (editor.parent == null && !typed) MaterialTheme.typography.titleMedium
                                else MaterialTheme.typography.bodyMedium,
                            enabled = !action.busy, maxLines = 6,
                        )
                        LaunchedEffect(Unit) { focus.requestFocus() }
                        if (format == "code" || format == "markdown") {
                            TextFieldLine(if (format == "code") "コード本文" else "Markdown本文",
                                content, { content = it; changed = true }, 6, enabled = !action.busy)
                        }
                        var showDescription by rememberSaveable { mutableStateOf(description.isNotEmpty()) }
                        if (showDescription) TextFieldLine("説明", description, { description = it; changed = true }, 2, enabled = !action.busy)
                        else TextButton({ showDescription = true }, enabled = !action.busy) { Text("説明を追加") }
                    }
                }
                if (!deleting && !move && context != null && current != null && current.id == node?.id) {
                    context.nodes.take(3).forEach { child ->
                        if (!child.blank) Text(child.label(current.key), style = MaterialTheme.typography.bodyMedium,
                            color = MaterialTheme.colorScheme.onSurfaceVariant, maxLines = 2, overflow = TextOverflow.Ellipsis)
                    }
                }
            }
        }
    }
    if (deleting) {
        com.aoitalk.mobile.InPlace(null, ::cancel, bar = false, scroll = false) {
            Surface(shape = MaterialTheme.shapes.large, modifier = Modifier.fillMaxWidth().padding(12.dp)) {
                Box(Modifier.padding(12.dp)) { form() }
            }
        }
    } else {
        BackHandler { cancel() }
        form()
    }
    if (discard) Confirm("未保存の入力を破棄しますか？", "破棄", { discard = false }, close)
}

@Composable
private fun MoveTarget(
    client: MobileClient, node: Node, project: String?, enabled: Boolean,
    selected: DocsBranch?, choose: (DocsBranch?) -> Unit,
) {
    var query by remember { mutableStateOf("") }
    var target by remember { mutableStateOf<String?>(null) }
    TextFieldLine("移動先を検索", query, { query = it; target = null; choose(null) }, enabled = enabled)
    val id = target
    if (id != null) {
        Load(id, fetch = { client.browse(id, project) }) { branch ->
            if (branch.accepts(node)) {
                LaunchedEffect(branch) { choose(branch) }
                Text((branch.ancestors.map { it.text("title") } + requireNotNull(branch.parent).label()).joinToString(" / "))
            } else Notice("権限、所属、親子関係の制約でこの場所には移動できません。")
            TextButton({ target = null; choose(null) }, enabled = enabled) { Text("選び直す") }
        }
    } else if (query.isNotBlank() && selected == null) {
        Load(query, fetch = { delay(250); client.findDocs(query, node.project, 20) }) { matches ->
            if (matches.items.isEmpty()) Notice("該当するページがありません。")
            for (entry in matches.items) ItemRow(entry.text("title"), entry.str("parent_title")) {
                if (enabled) target = entry.text("id")
            }
        }
    }
}
