package com.aoitalk.mobile

import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.BackHandler
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.activity.viewModels
import androidx.compose.foundation.clickable
import androidx.compose.foundation.isSystemInDarkTheme
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalFocusManager
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import java.time.OffsetDateTime
import java.time.ZoneId
import java.time.format.DateTimeFormatter

@Composable
internal fun Heading(text: String, modifier: Modifier = Modifier) {
    Text(text, modifier.semantics { heading() }, style = MaterialTheme.typography.titleLarge,
        fontWeight = FontWeight.SemiBold, maxLines = 2, overflow = TextOverflow.Ellipsis)
}

@Composable
internal fun Notice(message: String?) {
    if (message != null) {
        Text(message, Modifier.padding(vertical = 8.dp).semantics { liveRegion = LiveRegionMode.Polite },
            style = MaterialTheme.typography.bodyMedium, color = MaterialTheme.colorScheme.onSurfaceVariant)
    }
}

@Composable
internal fun Confirm(title: String, action: String, close: () -> Unit, confirm: () -> Unit) {
    AlertDialog(onDismissRequest = close, title = { Text(title) },
        confirmButton = { TextButton({ close(); confirm() }) { Text(action) } },
        dismissButton = { TextButton(close) { Text("キャンセル") } })
}

@Composable
internal fun Workspace(state: Screen, model: WorkspaceModel) {
    var discard by remember { mutableStateOf(false) }
    val list = rememberLazyListState()
    val focus = LocalFocusManager.current
    var query by remember { mutableStateOf(state.search) }
    LaunchedEffect(Unit) {
        if (!state.busy && state.page == null && state.message == null) model.load()
    }
    LaunchedEffect(state.search) { query = state.search; list.scrollToItem(0) }
    if (discard) Confirm("端末に保存した訂正案を削除しますか？", "削除", { discard = false }, model::discardPending)
    if (state.detail != null) {
        Detail(state, state.detail, model)
        return
    }

    Row(Modifier.fillMaxWidth().padding(vertical = 4.dp), verticalAlignment = Alignment.CenterVertically) {
        Heading("個人の記憶", Modifier.weight(1f))
        if (state.pending == null) {
            TextButton(model::create, enabled = !state.busy) { Text("追加") }
        }
        TextButton({ model.load(state.search) }, enabled = !state.busy) { Text("再取得") }
    }

    val valid = query.codePointCount(0, query.length) <= 200
    val search = { if (valid) { focus.clearFocus(); model.load(query) } }
    OutlinedTextField(query, { query = it }, Modifier.fillMaxWidth(), enabled = !state.busy, singleLine = true,
        isError = !valid,
        label = { Text(if (!valid) "200文字以内で入力" else "検索語") },
        keyboardOptions = KeyboardOptions(imeAction = ImeAction.Search),
        keyboardActions = KeyboardActions(onSearch = { search() }),
        trailingIcon = { TextButton(search, enabled = valid && !state.busy) { Text("検索") } })
    Notice(state.message)
    LazyColumn(Modifier.fillMaxSize(), state = list, contentPadding = PaddingValues(vertical = 8.dp)) {
        state.pending?.let { edit ->
            item {
                Text(if (edit.attempted) "結果の確認が必要な訂正案" else "未送信の訂正案",
                    style = MaterialTheme.typography.titleMedium)
                SelectionContainer { Text(edit.content, Modifier.padding(vertical = 8.dp)) }
                Row {
                    if (!edit.attempted) {
                        Button(model::sendPending, enabled = !state.offline && !state.busy) { Text("訂正を送信") }
                    }
                    TextButton({ discard = true }, enabled = !state.busy) { Text("訂正案を削除") }
                }
                HorizontalDivider()
            }
        }
        state.page?.let { page ->
            item {
                val caption = when {
                    page.items.isEmpty() && state.search.isNotEmpty() -> "検索に一致する項目がありません。"
                    page.items.isEmpty() -> "表示できる項目はありません。"
                    page.more -> page.items.size.toString() + "件を表示中"
                    else -> page.items.size.toString() + "件"
                }
                Notice(caption)
            }
            items(page.items, key = { it.id }) { entry ->
                Column(Modifier.fillMaxWidth().clickable(enabled = !state.busy) {
                    focus.clearFocus()
                    model.select(entry)
                }.padding(vertical = 12.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                    Text(entry.title.ifBlank { "無題" }, maxLines = 2, overflow = TextOverflow.Ellipsis,
                        style = MaterialTheme.typography.titleMedium)
                    if (entry.body.isNotBlank() && entry.body != entry.title) {
                        Text(entry.body, maxLines = 2, overflow = TextOverflow.Ellipsis,
                            style = MaterialTheme.typography.bodyMedium, color = MaterialTheme.colorScheme.onSurfaceVariant)
                    }
                    Metadata(entry)
                }
                HorizontalDivider()
            }
        }
    }
}

@Composable
private fun Metadata(entry: Entry) {
    val status = when (entry.status) {
        "active" -> "有効"
        "in_progress" -> "進行中"
        "waiting_next_occurrence" -> "次回待ち"
        "completed", "closed" -> "完了"
        "succeeded" -> "成功"
        "failed" -> "失敗"
        "cancelled" -> "キャンセル済み"
        "open", "todo" -> "オープン"
        else -> entry.status
    }
    val source = when (entry.source) {
        "manual" -> "本人入力"
        "manual_update" -> "本人が編集"
        "agent_tool_current_chat", "learning_capture_model" -> "会話から記録"
        else -> entry.source
    }
    val updated = remember(entry.updated) {
        runCatching {
            OffsetDateTime.parse(entry.updated).atZoneSameInstant(ZoneId.systemDefault())
                .format(DateTimeFormatter.ofPattern("yyyy/MM/dd HH:mm"))
        }.getOrDefault(entry.updated.replace('T', ' ').take(16))
    }
    val info = listOf(status, source, updated)
        .filter { it.isNotBlank() }.joinToString("  ·  ")
    if (info.isNotBlank()) Text(info, style = MaterialTheme.typography.bodySmall,
        color = MaterialTheme.colorScheme.onSurfaceVariant)
}

@Composable
private fun Detail(state: Screen, entry: Entry, model: WorkspaceModel) {
    var discard by remember { mutableStateOf(false) }
    var forget by remember { mutableStateOf(false) }
    fun cancelEdit() {
        if (state.creating) model.select(null) else model.draft(null)
    }
    fun leave() {
        when {
            state.busy -> return
            state.draft == null -> model.select(null)
            state.draft == entry.body -> cancelEdit()
            else -> discard = true
        }
    }
    BackHandler { leave() }
    if (discard) Confirm("編集中の内容を破棄しますか？", "破棄", { discard = false }, ::cancelEdit)
    if (forget) Confirm("この記憶を忘却しますか？", "忘却", { forget = false }, model::forget)
    Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
        TextButton(::leave, enabled = !state.busy) { Text(if (state.draft == null) "一覧へ戻る" else "キャンセル") }
        if (state.draft != null) {
            Button(model::save, enabled = state.canSubmit()) { Text(if (state.offline) "端末に保管" else "保存") }
        } else if (entry.version != null && state.pending == null) {
            TextButton({ model.draft(entry.body) }, enabled = !state.busy) { Text("訂正") }
            TextButton({ forget = true }, enabled = !state.busy && !state.offline) { Text("忘却") }
        }
    }
    Column(Modifier.verticalScroll(rememberScrollState()).padding(vertical = 12.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp)) {
        Notice(state.message)
        Heading(entry.title.ifBlank { "無題" })
        Metadata(entry)
        if (state.draft != null) {
            OutlinedTextField(state.draft, model::draft, Modifier.fillMaxWidth(), enabled = !state.busy,
                label = { Text(if (state.creating) "記憶する内容" else "訂正する内容") }, minLines = 5)
        } else {
            SelectionContainer { Text(entry.body) }
        }
    }
}
