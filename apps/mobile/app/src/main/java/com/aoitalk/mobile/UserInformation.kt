package com.aoitalk.mobile

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.aoitalk.mobile.docs.PersonalDocumentsTab
import com.aoitalk.mobile.operations.stamp
import java.time.LocalDate
import java.util.UUID

@OptIn(ExperimentalLayoutApi::class)
@Composable
internal fun UserInformation(client: MobileClient, factChanged: suspend (String?) -> Unit,
                             memory: () -> Unit, finance: () -> Unit, openDocument: (String) -> Unit) {
    val online by client.online.collectAsStateWithLifecycle()
    val permission by client.permissionRevision.collectAsStateWithLifecycle()
    var accepted by remember(client) { mutableLongStateOf(permission) }
    var history by remember(client) { mutableStateOf(false) }
    // Saveable so returning from a document's Docs page comes back to the same tab.
    var documents by rememberSaveable(client.scope) { mutableStateOf(false) }
    var offset by remember(client, history) { mutableIntStateOf(0) }
    var revision by remember(client) { mutableIntStateOf(0) }
    var notice by remember(client, history, permission) { mutableStateOf<String?>(null) }
    val api = remember(client, accepted) { PersonalFacts(client, factChanged) }
    var editing by remember(client, permission) { mutableStateOf(false) }
    var selected by remember(client, permission) { mutableStateOf<PersonalRecord?>(null) }

    FlowRow(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
        FilterChip(!history && !documents, { history = false; documents = false }, label = { Text("基本情報") })
        FilterChip(history && !documents, { history = true; documents = false }, label = { Text("履歴") })
        FilterChip(documents, { documents = true }, label = { Text("書類") })
        TextButton(memory) { Text("個人の記憶") }
        TextButton(finance) { Text("家計簿") }
    }
    if (permission != accepted) {
        Notice("アクセス権が変わりました。本人の情報を再確認してください。")
        OutlinedButton({ accepted = permission }, enabled = online) { Text("再確認") }
        return
    }
    if (documents) {
        PersonalDocumentsTab(client, openDocument)
        return
    }

    if (editing) {
        FactEditor(api, selected, online) { result ->
            editing = false
            selected = null
            notice = result
            if (result != null) offset = 0
            revision++
        }
    }
    if (!online) {
        Notice("オフラインです。基本情報は接続後に確認できます。")
        return
    }
    Notice(notice)
    Load(client, history, offset, revision, accepted, fetch = { api.readPersonalFacts(history, offset) }) { page ->
        Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
            Text(if (history) "変更履歴" else "本人とAIで使う情報", Modifier.weight(1f),
                style = MaterialTheme.typography.titleMedium)
            TextButton({ notice = null; revision++ }) { Text("再取得") }
            if (!history) Button({ selected = null; editing = true }) { Text("追加") }
        }
        LazyColumn(Modifier.fillMaxSize()) {
            if (page.records.isEmpty()) item {
                Notice(when {
                    offset > 0 -> "このページには項目がありません。"
                    history -> "変更履歴はありません。"
                    else -> "好みや持ち物などを「追加」から記録できます。"
                })
            }
            items(page.records, key = { it.id }) { row ->
                FactRow(row, history) { selected = row; editing = true }
            }
            if (offset > 0 || page.more) item {
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
                    TextButton({ offset -= FACT_LIMIT }, enabled = offset > 0) { Text("前へ") }
                    TextButton({ offset += FACT_LIMIT }, enabled = page.more) { Text("次へ") }
                }
            }
        }
    }
}

@Composable
private fun FactRow(row: PersonalRecord, history: Boolean, edit: () -> Unit) {
    val source = when (row.source) {
        "manual" -> "本人入力"
        "manual_update" -> "本人が編集"
        "agent_tool_current_chat", "learning_capture_model" -> "会話から記録"
        else -> "記録"
    }
    val state = when (row.status) {
        "active" -> "現在"
        "superseded" -> "旧版"
        "forgotten" -> "忘却済み"
        "candidate" -> "候補"
        "rejected" -> "却下"
        else -> row.status
    }
    val colors = MaterialTheme.colorScheme
    val label = row.fact.category + " / " + row.fact.name
    val modifier = if (history) Modifier else Modifier.clickable(onClickLabel = "編集", role = Role.Button, onClick = edit)
    Column(modifier.fillMaxWidth().padding(vertical = 12.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Text(label, Modifier.weight(1f), style = MaterialTheme.typography.labelLarge, color = colors.onSurfaceVariant)
            Text(if (history) state else "編集", style = MaterialTheme.typography.labelLarge, color = colors.primary)
        }
        Text(row.fact.value, style = MaterialTheme.typography.titleMedium)
        val observation = if (row.fact.observed.isBlank()) "" else "　確認日 " + row.fact.observed
        Text(source + "　" + row.version + "版" + observation, style = MaterialTheme.typography.bodySmall,
            color = colors.onSurfaceVariant)
        if (history) Text("記録日時 " + stamp(row.recorded), style = MaterialTheme.typography.bodySmall,
            color = colors.onSurfaceVariant)
    }
    HorizontalDivider()
}

@Composable
private fun FactEditor(api: PersonalFacts, original: PersonalRecord?, online: Boolean, close: (String?) -> Unit) {
    val action = rememberAction(api)
    var previous by remember { mutableStateOf(original) }
    var draft by remember { mutableStateOf(original?.fact ?: PersonalFact()) }
    var discard by remember { mutableStateOf(false) }
    var forget by remember { mutableStateOf(false) }
    var conflict by remember { mutableStateOf(false) }
    var latest by remember { mutableStateOf<PersonalRecord?>(null) }
    val fact = draft.trimmed()
    val request = remember(fact) { UUID.randomUUID().toString() }
    fun cancel() {
        if (action.busy) return
        if (draft == (original?.fact ?: PersonalFact())) close(null) else discard = true
    }
    fun save() {
        val problem = fact.problem(previous?.fact)
        if (problem != null) { action.message = problem; return }
        action.run {
            try {
                api.savePersonalFact(previous, fact, request)
                close("ユーザー情報を保存しました。")
            } catch (error: RequestError) {
                if (error.status !in setOf(404, 409, 412)) throw error
                conflict = true
                action.message = "同じ項目が更新された可能性があります。入力内容を残しています。"
            }
        }
    }
    val enabled = online && !action.busy
    AlertDialog(
        onDismissRequest = ::cancel,
        title = { Text(if (previous == null) "項目を追加" else "項目を編集") },
        text = {
            Column(Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                if (!online) Notice("オフラインです。入力内容はこの画面に残っています。")
                else {
                    if (previous == null) {
                        TextFieldLine("分類（例　好み）", draft.category, {
                            draft = draft.copy(category = it); latest = null; conflict = false; action.message = null
                        }, enabled = !action.busy)
                        TextFieldLine("項目名（例　飲み物）", draft.name, {
                            draft = draft.copy(name = it); latest = null; conflict = false; action.message = null
                        }, enabled = !action.busy)
                    } else Text(draft.category + " / " + draft.name, style = MaterialTheme.typography.titleMedium)
                    TextFieldLine("内容", draft.value, { draft = draft.copy(value = it) }, enabled = !action.busy)
                    TextFieldLine(if (previous?.fact?.observed.isNullOrEmpty()) "確認日（任意・年-月-日）" else "確認日（年-月-日）",
                        draft.observed, { draft = draft.copy(observed = it) },
                        enabled = !action.busy)
                    Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
                        TextButton({ draft = draft.copy(observed = LocalDate.now().toString()) }, enabled = !action.busy) {
                            Text("今日を入力")
                        }
                        if (original != null && !conflict && previous == original && draft == original.fact) {
                            TextButton({ forget = true }, enabled = enabled) {
                                Text("この項目を忘れる", color = MaterialTheme.colorScheme.error)
                            }
                        }
                    }
                    ActionStatus(action)
                    if (conflict) {
                        TextButton({
                            action.run {
                                latest = null
                                latest = api.readPersonalFacts(false, 0).records.find { saved ->
                                    if (previous != null) saved.identity == previous?.identity
                                    else saved.fact.category == fact.category && saved.fact.name == fact.name
                                }
                                if (latest == null) action.message = "最新の一覧で対象を確認してください。"
                            }
                        }, enabled = enabled) { Text("最新の記録と比較") }
                        latest?.let { row ->
                            SelectionContainer { Text("第" + row.version + "版　" + row.fact.value + "　" + row.fact.observed) }
                            OutlinedButton({
                                previous = row
                                draft = draft.copy(category = row.fact.category, name = row.fact.name)
                                conflict = false
                                latest = null
                                action.message = "内容と確認日を見直して保存してください。"
                            }, enabled = enabled) { Text("この版をもとに編集") }
                        }
                    }
                }
            }
        },
        confirmButton = {
            Button(::save, enabled = enabled && !conflict && fact != previous?.fact) {
                Text(if (action.busy) "処理中…" else "保存")
            }
        },
        dismissButton = { TextButton(::cancel, enabled = !action.busy) { Text("キャンセル") } },
    )
    if (discard) Confirm("保存していない内容を破棄しますか？", "破棄", { discard = false }) { close(null) }
    if (forget && original != null && enabled) Confirm(
        "この項目を今後の会話に使わないようにしますか？ 履歴は残ります。", "忘れる", { forget = false },
    ) {
        action.run {
            try {
                api.forget(original)
                close("今後の会話に使わないようにしました。")
            } catch (error: RequestError) {
                if (error.status == 409) conflict = true
                throw error
            }
        }
    }
}
