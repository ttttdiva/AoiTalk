package com.aoitalk.mobile.docs

import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalUriHandler
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.unit.dp
import com.aoitalk.mobile.*

/** The receipt ledger and the rows waiting for the owner's check. */
@Composable
internal fun IntakeTab(client: MobileClient, act: Action, active: Boolean, open: (String) -> Unit) {
    var reviewOnly by remember { mutableStateOf(true) }
    var correcting by remember { mutableStateOf<IntakeRecord?>(null) }
    var instructing by remember { mutableStateOf<IntakeRecord?>(null) }
    var askingAoidots by remember { mutableStateOf<IntakeRecord?>(null) }
    Column(Modifier.fillMaxSize()) {
        Actions {
            FilterChip(reviewOnly, { reviewOnly = true; act.message = null }, { Text("要確認") }, enabled = !act.busy)
            FilterChip(!reviewOnly, { reviewOnly = false; act.message = null }, { Text("すべて") }, enabled = !act.busy)
            TextButton({ act.refresh() }, enabled = active) { Text("一覧を更新") }
        }
        ActionStatus(act)
        Load(client, reviewOnly, act.revision, fetch = { Loaded(client.intakeRecords(reviewOnly)) }) { loaded ->
            val records = loaded.records
            if (records == null) Notice("このサーバーでは受付台帳を利用できません。")
            else LazyColumn(contentPadding = PaddingValues(bottom = 20.dp)) {
                if (records.isEmpty()) item {
                    Notice(if (reviewOnly) "確認が必要な項目はありません。" else "受付履歴はありません。")
                }
                items(records, key = { it.id }) { record ->
                    IntakeRow(record, active, busy = act.busy,
                        correct = { correcting = record },
                        retry = { instruction ->
                            act.run {
                                val done = client.retryIntake(record.id, instruction)
                                act.refresh(
                                    if (done) "再試行しました。結果を一覧に反映しました。"
                                    else "再試行できませんでした。一覧を更新しました。",
                                )
                            }
                        },
                        instruct = { instructing = record },
                        askAoidots = { askingAoidots = record },
                        createTask = { candidate ->
                            act.run {
                                val done = client.createIntakeTask(record.id, candidate)
                                act.refresh(if (done) "タスクを作成しました。" else "タスクを作成できませんでした。一覧を更新しました。")
                            }
                        },
                        open = open)
                }
            }
        }
    }
    correcting?.let { record ->
        CorrectionDialog(record, active, { correcting = null }) { route, note ->
            correcting = null
            act.run {
                val done = client.correctIntake(record.id, route, null, note)
                act.refresh(if (done) "振り分けを訂正しました。" else "訂正できませんでした。一覧を更新しました。")
            }
        }
    }
    instructing?.let { record ->
        InstructionDialog(record, active && !act.busy, { instructing = null }) { instruction ->
            instructing = null
            act.run {
                val done = client.retryIntake(record.id, instruction)
                act.refresh(
                    if (done) "指示を付けて再試行しました。結果を一覧に反映しました。"
                    else "再試行できませんでした。一覧を更新しました。",
                )
            }
        }
    }
    askingAoidots?.let { record ->
        AoidotsDialog(record, active && !act.busy, { askingAoidots = null }) { note ->
            askingAoidots = null
            act.run {
                val chatId = client.requestIntakeAoidots(record.id, note)
                if (chatId != null) {
                    act.refresh("AoiDotsに依頼しました。受付記録とは別に、チャットで対応します。")
                    open("work/$chatId")
                } else {
                    act.refresh("AoiDotsに依頼できませんでした。一覧を更新しました。")
                }
            }
        }
    }
}

/** Load needs a non-null result, and "this server has no ledger" is one. */
private class Loaded(val records: List<IntakeRecord>?)

@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun IntakeRow(
    record: IntakeRecord, active: Boolean, busy: Boolean,
    correct: () -> Unit, retry: (String) -> Unit, instruct: () -> Unit, askAoidots: () -> Unit,
    createTask: (Int) -> Unit, open: (String) -> Unit,
) {
    val uri = LocalUriHandler.current
    Column(Modifier.fillMaxWidth().padding(vertical = 8.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
        Text(record.title.ifBlank { "無題" }, style = MaterialTheme.typography.titleMedium, maxLines = 2)
        FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
            Badge(intakeLabel(record.route))
            if (record.kind.isNotEmpty()) Badge(record.kind)
            if (record.needsReview) Badge("要確認", MaterialTheme.colorScheme.tertiaryContainer)
            if (record.status == "duplicate") Badge("重複", MaterialTheme.colorScheme.surfaceVariant)
            if (record.status == "failed") Badge("失敗", MaterialTheme.colorScheme.errorContainer)
            if (record.corrected) Badge("訂正済み", MaterialTheme.colorScheme.surfaceVariant)
            if (record.aoidotsChatId.isNotBlank()) Badge("AoiDots依頼済み", MaterialTheme.colorScheme.secondaryContainer)
        }
        val facts = listOfNotNull(
            dateLabel(record.created).takeIf { record.created.isNotBlank() },
            if (record.canRetry) null else record.confidence?.let { "信頼度 $it%" },
        )
        if (facts.isNotEmpty()) Text(facts.joinToString("　"), style = MaterialTheme.typography.labelMedium,
            color = MaterialTheme.colorScheme.onSurfaceVariant)
        val guide = record.guide
        if (guide != null && record.canRetry) {
            Column(verticalArrangement = Arrangement.spacedBy(2.dp)) {
                if (guide.stage.isNotBlank()) Text("失敗した工程: ${guide.stage}",
                    style = MaterialTheme.typography.bodyMedium, color = MaterialTheme.colorScheme.onSurface)
                if (guide.cause.isNotBlank()) Text(guide.cause,
                    style = MaterialTheme.typography.bodyMedium, color = MaterialTheme.colorScheme.onSurface)
                if (guide.state.isNotBlank()) Text(guide.state,
                    style = MaterialTheme.typography.bodyMedium, color = MaterialTheme.colorScheme.onSurfaceVariant)
                if (guide.next.isNotBlank()) Text(guide.next,
                    style = MaterialTheme.typography.bodyMedium, color = MaterialTheme.colorScheme.onSurfaceVariant)
                if (guide.code.isNotBlank()) Text("コード: ${guide.code}",
                    style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
            }
        } else {
            for (line in listOf(record.destinationName, record.reason)) {
                if (line.isNotBlank()) Text(line, style = MaterialTheme.typography.bodyMedium,
                    color = MaterialTheme.colorScheme.onSurfaceVariant, maxLines = 3)
            }
        }
        if (guide != null && record.canRetry && record.destinationName.isNotBlank() &&
            record.destinationName != "要確認"
        ) {
            Text(record.destinationName, style = MaterialTheme.typography.bodyMedium,
                color = MaterialTheme.colorScheme.onSurfaceVariant, maxLines = 3)
        }
        record.tasks.forEach { task ->
            Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                Text("タスク候補: " + task.title + if (task.due.isBlank()) "" else "（" + task.due + "）",
                    Modifier.weight(1f), style = MaterialTheme.typography.bodyMedium, maxLines = 3)
                if (task.createdTaskId != null) Text("作成済み", style = MaterialTheme.typography.labelMedium)
                else TextButton({ createTask(task.index) }, enabled = active && !busy) { Text("タスクにする") }
            }
        }
        if (record.canRetry) {
            Text("保存済みの原本を、そのままの内容でもう一度処理します。",
                style = MaterialTheme.typography.labelMedium, color = MaterialTheme.colorScheme.onSurfaceVariant)
            FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp),
                verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Button({ retry("") }, enabled = active && !busy) { Text("再試行") }
                OutlinedButton(instruct, enabled = active && !busy) { Text("指示追加") }
                if (record.aoidotsChatId.isNotBlank()) {
                    OutlinedButton({ open("work/" + record.aoidotsChatId) }, enabled = active && !busy) {
                        Text("AoiDots")
                    }
                } else {
                    OutlinedButton(askAoidots, enabled = active && !busy) { Text("AoiDots") }
                }
            }
            Text("指示追加は入力後に再試行します。AoiDotsは確認してから依頼します。",
                style = MaterialTheme.typography.labelMedium, color = MaterialTheme.colorScheme.onSurfaceVariant)
        }
        Actions {
            OutlinedButton(correct, enabled = active && !busy) { Text("振り分けを訂正") }
            val node = record.nodeId
            val link = record.link
            if (node != null) TextButton({ open(node) }, enabled = active) { Text("保存先を開く") }
            else if (link != null) TextButton({ runCatching { uri.openUri(link) } }) { Text("保存先を開く") }
        }
        HorizontalDivider()
    }
}

@Composable
private fun Badge(label: String, color: androidx.compose.ui.graphics.Color = MaterialTheme.colorScheme.secondaryContainer) {
    Surface(color = color, shape = MaterialTheme.shapes.small) {
        Text(label, Modifier.padding(horizontal = 8.dp, vertical = 2.dp), style = MaterialTheme.typography.labelMedium)
    }
}

@Composable
private fun CorrectionDialog(
    record: IntakeRecord, active: Boolean, close: () -> Unit, send: (String, String) -> Unit,
) {
    var selected by remember(record.id) { mutableStateOf<String?>(null) }
    var note by remember(record.id) { mutableStateOf("") }
    AlertDialog(onDismissRequest = close,
        title = { Text("振り分けを訂正") },
        text = {
            Column(Modifier.verticalScroll(rememberScrollState())) {
                intakeChoices.forEach { choice ->
                    Row(Modifier.fillMaxWidth().heightIn(min = 48.dp).selectable(choice.value == selected,
                        role = Role.RadioButton) { selected = choice.value },
                        verticalAlignment = Alignment.CenterVertically) {
                        RadioButton(choice.value == selected, null)
                        Text(choice.label, Modifier.padding(start = 8.dp))
                    }
                }
                TextFieldLine("補足（任意）", note, { note = it.take(1000) }, 2)
            }
        },
        confirmButton = {
            TextButton({ selected?.let { send(it, note) } }, enabled = active && selected != null) { Text("送信") }
        },
        dismissButton = { TextButton(close) { Text("やめる") } })
}

@Composable
private fun InstructionDialog(
    record: IntakeRecord, active: Boolean, close: () -> Unit, send: (String) -> Unit,
) {
    var note by remember(record.id) { mutableStateOf("") }
    AlertDialog(onDismissRequest = close,
        title = { Text("指示を追加") },
        text = {
            Column(Modifier.verticalScroll(rememberScrollState())) {
                record.guide?.let { guide ->
                    if (guide.next.isNotBlank()) Text(guide.next, style = MaterialTheme.typography.bodyMedium)
                }
                Text("原本を入れ直す必要はありません。追加の指示だけを書いてください。",
                    style = MaterialTheme.typography.bodyMedium,
                    color = MaterialTheme.colorScheme.onSurfaceVariant)
                TextFieldLine("追加指示", note, { note = it.take(1000) }, 3)
            }
        },
        confirmButton = {
            TextButton({ send(note.trim()) }, enabled = active && note.isNotBlank()) { Text("指示して再試行") }
        },
        dismissButton = { TextButton(close) { Text("やめる") } })
}

@Composable
private fun AoidotsDialog(
    record: IntakeRecord, active: Boolean, close: () -> Unit, send: (String) -> Unit,
) {
    var note by remember(record.id) { mutableStateOf("") }
    AlertDialog(onDismissRequest = close,
        title = { Text("AoiDotsに依頼") },
        text = {
            Column(
                Modifier.verticalScroll(rememberScrollState()),
                verticalArrangement = Arrangement.spacedBy(4.dp),
            ) {
                Text("受付IDと失敗した工程、候補の保存先、原本への参照を渡します。",
                    style = MaterialTheme.typography.bodyMedium)
                record.guide?.let { guide ->
                    if (guide.stage.isNotBlank()) Text("工程: ${guide.stage}",
                        style = MaterialTheme.typography.bodyMedium,
                        color = MaterialTheme.colorScheme.onSurfaceVariant)
                    if (guide.cause.isNotBlank()) Text(guide.cause,
                        style = MaterialTheme.typography.bodyMedium,
                        color = MaterialTheme.colorScheme.onSurfaceVariant)
                    if (guide.state.isNotBlank()) Text(guide.state,
                        style = MaterialTheme.typography.bodyMedium,
                        color = MaterialTheme.colorScheme.onSurfaceVariant)
                }
                if (record.destinationName.isNotBlank() && record.destinationName != "要確認") {
                    Text("候補の保存先: ${record.destinationName}",
                        style = MaterialTheme.typography.bodyMedium,
                        color = MaterialTheme.colorScheme.onSurfaceVariant)
                }
                Text("依頼しても、保存完了にはなりません。チャットで対応します。",
                    style = MaterialTheme.typography.bodyMedium,
                    color = MaterialTheme.colorScheme.onSurfaceVariant)
                TextFieldLine("追加の指示（任意）", note, { note = it.take(1000) }, 2)
            }
        },
        confirmButton = {
            TextButton({ send(note.trim()) }, enabled = active) { Text("依頼する") }
        },
        dismissButton = { TextButton(close) { Text("やめる") } })
}
