package com.aoitalk.mobile.docs

import android.content.Context
import android.net.Uri
import android.provider.OpenableColumns
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.aoitalk.mobile.*
import com.aoitalk.mobile.operations.stamp
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import java.time.LocalDate

private data class DocumentOverview(
    val drive: DocumentDrive, val followups: List<DocumentFollowup>, val receipts: DocumentReceipts,
    val unconfirmed: List<ClipTicket>,
)

/** The 書類 tab. Nothing is shown from a previous account, grant generation or offline copy. */
@Composable
internal fun PersonalDocumentsTab(client: MobileClient, open: (String) -> Unit) {
    val context = LocalContext.current.applicationContext
    val online by client.online.collectAsStateWithLifecycle()
    val access by client.permissionRevision.collectAsStateWithLifecycle()
    val journal = remember(client, access, context) { ClipJournal(client, context) }
    val api = remember(client, journal) { PersonalDocuments(client, journal) }
    val action = rememberAction(api)
    var offset by remember(api) { mutableIntStateOf(0) }
    var adding by remember(api) { mutableStateOf(false) }
    var accepting by remember(api) { mutableStateOf<DocumentFollowup?>(null) }
    var dismissing by remember(api) { mutableStateOf<DocumentFollowup?>(null) }
    val list = rememberLazyListState()
    val enabled = online && !action.busy

    fun attempt(work: suspend () -> Unit) = action.run {
        try {
            work()
        } catch (cancelled: CancellationException) {
            throw cancelled
        } catch (error: Exception) {
            action.message = documentFailure(error)
        }
    }

    if (adding) AddDocument(client, api, journal, { adding = false; action.refresh() }) { id ->
        adding = false
        open(id)
    }
    accepting?.let { followup ->
        AcceptDialog(followup, enabled, { accepting = null }) { date ->
            accepting = null
            attempt {
                api.accept(followup, date)
                action.refresh("タスクに登録しました。")
            }
        }
    }
    dismissing?.let { followup ->
        Confirm("「" + followup.name + "」の" + followup.kindLabel + "を見送りますか？", "見送る", { dismissing = null }) {
            attempt {
                api.dismiss(followup)
                action.refresh("見送りました。")
            }
        }
    }

    Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
        Button({ adding = true }, enabled = online) { Text("書類を追加") }
        Spacer(Modifier.weight(1f))
        TextButton({ action.refresh() }, enabled = enabled) { Text("再取得") }
    }
    ActionStatus(action)
    if (!online) {
        Notice("オフライン")
        return
    }
    Load(api, action.revision, offset, fetch = {
        val drive = api.drive()
        DocumentOverview(drive, api.followups(), api.receipts(offset),
            drive.archiveId?.let { api.unconfirmed(it) }.orEmpty())
    }) { overview ->
        LazyColumn(Modifier.fillMaxSize(), state = list, contentPadding = PaddingValues(bottom = 24.dp)) {
            if (overview.unconfirmed.isNotEmpty()) items(overview.unconfirmed, key = { "pending:" + it.key }) { ticket ->
                ToolRow("追加の受付が未確認　" + ticket.key.take(8), "照合") {
                    if (enabled) attempt {
                        val receipt = journal.reconcile(ticket)
                        if (receipt == null) action.message = "受付を確認できません。"
                        else action.refresh("受付を確認しました。")
                    }
                }
            }
            item { Heading("期限と再確認") }
            if (overview.followups.isEmpty()) item { Notice("確認する提案はありません。") }
            items(overview.followups, key = { "followup:" + it.id }) { followup ->
                FollowupRow(followup, enabled, { open(followup.topicId) }, { accepting = followup }, { dismissing = followup })
            }
            item {
                Heading("Google Driveの取込")
                DriveSummary(overview.drive)
            }
            val receipts = overview.receipts
            if (receipts.items.isEmpty() && offset == 0) item { Notice("取込の記録はありません。") }
            items(receipts.items, key = { "receipt:" + it.id }) { receipt ->
                ReceiptRow(receipt, enabled, enabled && overview.drive.connected, { receipt.topicId?.let(open) }) {
                    attempt {
                        val saved = api.retry(receipt)
                        action.refresh(if (saved.status == "stored") "「" + saved.name + "」を取り込みました。"
                            else saved.error ?: receiptStatusLabel(saved.status))
                    }
                }
            }
            if (offset > 0 || receipts.more) item {
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
                    TextButton({ offset = (offset - RECEIPT_LIMIT).coerceAtLeast(0) }, enabled = offset > 0) { Text("前へ") }
                    TextButton({ offset += RECEIPT_LIMIT }, enabled = receipts.more) { Text("次へ") }
                }
            }
        }
    }
}

@Composable
private fun Heading(text: String) {
    Text(text, Modifier.padding(top = 16.dp, bottom = 4.dp), style = MaterialTheme.typography.titleMedium)
}

@Composable
private fun Detail(text: String) {
    Text(text, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
}

/** A text button's rounded shape would clip the first characters of a two-line name. */
@Composable
private fun DocumentLink(name: String, enabled: Boolean, open: () -> Unit) {
    val colors = MaterialTheme.colorScheme
    Text(name, Modifier.clickable(enabled = enabled, onClickLabel = "書類を開く", role = Role.Button, onClick = open)
        .heightIn(min = 40.dp).wrapContentHeight(), style = MaterialTheme.typography.titleMedium,
        color = if (enabled) colors.primary else colors.onSurfaceVariant, maxLines = 2,
        overflow = TextOverflow.Ellipsis)
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun FollowupRow(followup: DocumentFollowup, enabled: Boolean, open: () -> Unit, accept: () -> Unit,
                        dismiss: () -> Unit) {
    val colors = MaterialTheme.colorScheme
    Column(Modifier.fillMaxWidth().padding(vertical = 8.dp), verticalArrangement = Arrangement.spacedBy(2.dp)) {
        Text(followup.kindLabel + "　" + followup.suggestedDate, style = MaterialTheme.typography.labelLarge,
            color = if (followup.kind == "printed_deadline") colors.primary else colors.tertiary)
        DocumentLink(followup.name, enabled, open)
        Text(followup.action, style = MaterialTheme.typography.bodyMedium)
        Detail("根拠：" + followup.basis)
        Detail(followup.page.toString() + "頁　" + followup.fieldLabel + "の記載日 " + followup.printedDate)
        FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            OutlinedButton(accept, enabled = enabled) { Text("タスクに登録") }
            TextButton(dismiss, enabled = enabled) { Text("見送る") }
        }
    }
    HorizontalDivider(color = colors.outlineVariant)
}

@Composable
private fun AcceptDialog(followup: DocumentFollowup, enabled: Boolean, close: () -> Unit, accept: (LocalDate) -> Unit) {
    var text by remember(followup.id) { mutableStateOf(followup.suggestedDate) }
    val date = text.trim().takeIf { it.length == 10 }?.let { runCatching { LocalDate.parse(it) }.getOrNull() }
    AlertDialog(
        onDismissRequest = close,
        title = { Text("タスクに登録") },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Text(followup.name + "　" + followup.action)
                TextFieldLine("通知日（年-月-日 9:00）", text, { text = it }, enabled = enabled)
                if (date == null) Detail("日付の形式が正しくありません。")
            }
        },
        confirmButton = { Button({ date?.let(accept) }, enabled = enabled && date != null) { Text("登録") } },
        dismissButton = { TextButton(close) { Text("キャンセル") } },
    )
}

@Composable
private fun DriveSummary(drive: DocumentDrive) {
    if (!drive.configured) {
        Notice("このサーバーではGoogle Driveの取込を利用できません。")
        return
    }
    Column(Modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(2.dp)) {
        Text(if (!drive.connected) "未接続" else "接続中　" + drive.email.orEmpty(),
            style = MaterialTheme.typography.bodyMedium)
        drive.folder?.let {
            Text("フォルダ　" + it + if (drive.enabled) "" else "（取込停止中）", style = MaterialTheme.typography.bodyMedium)
        }
        drive.lastSync?.let { Detail("最終同期　" + stamp(it)) }
        Detail("保存 " + drive.stored + "・失敗 " + drive.failed + "・待ち " + drive.waiting +
            "・対象外 " + drive.excluded + "・ゴミ箱 " + drive.trashed)
        val sync = driveSyncLabel(drive.syncStatus)
        if (sync.isNotEmpty()) Text(sync, style = MaterialTheme.typography.bodySmall,
            color = MaterialTheme.colorScheme.error)
    }
    HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
}

@Composable
private fun ReceiptRow(receipt: DocumentReceipt, enabled: Boolean, canImport: Boolean, open: () -> Unit,
                       import: () -> Unit) {
    Column(Modifier.fillMaxWidth().padding(vertical = 8.dp), verticalArrangement = Arrangement.spacedBy(2.dp)) {
        if (receipt.topicId != null) DocumentLink(receipt.name, enabled, open)
        else Text(receipt.name, style = MaterialTheme.typography.titleMedium, maxLines = 2,
            overflow = TextOverflow.Ellipsis)
        Text(receiptStatusLabel(receipt.status) + (if (receipt.replacement) "　差替え" else "") +
            (if (receipt.duplicate) "　保存済みの書類と同一" else ""), style = MaterialTheme.typography.labelLarge,
            color = if (receipt.status == "failed") MaterialTheme.colorScheme.error
            else MaterialTheme.colorScheme.onSurface)
        receipt.error?.let { Detail(it) }
        if (receipt.status == "stored" || receipt.preserved) {
            Detail(preservationLabel(receipt))
            Detail(readingLabel(receipt))
        }
        trashLabel(receipt)?.let { Detail(it) }
        if (receipt.canImport) OutlinedButton(import, enabled = canImport) { Text("取り込む") }
    }
    HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
}

private fun displayName(context: Context, uri: Uri): String = runCatching {
    context.contentResolver.query(uri, arrayOf(OpenableColumns.DISPLAY_NAME), null, null, null)?.use {
        if (it.moveToFirst()) it.getString(0) else null
    }
}.getOrNull() ?: "ファイル"

internal fun <T> moved(items: List<T>, index: Int, step: Int): List<T> {
    val target = index + step
    if (index !in items.indices || target !in items.indices) return items
    return items.toMutableList().also { it.add(target, it.removeAt(index)) }
}

@Composable
private fun PageButton(label: String, enabled: Boolean, click: () -> Unit, content: @Composable () -> Unit) {
    IconButton(click, Modifier.size(44.dp).semantics { contentDescription = label }, enabled = enabled,
        content = content)
}

@Composable
private fun AddDocument(client: MobileClient, api: PersonalDocuments, journal: ClipJournal, close: () -> Unit,
                        open: (String) -> Unit) {
    val context = LocalContext.current.applicationContext
    val online by client.online.collectAsStateWithLifecycle()
    val action = rememberAction(api, "add")
    var files by remember(api) { mutableStateOf<List<Uri>>(emptyList()) }
    var names by remember(api) { mutableStateOf<Map<Uri, String>>(emptyMap()) }
    var skip by remember(api) { mutableStateOf(false) }
    var draft by remember(api) { mutableStateOf<ClipDraft?>(null) }
    var receipt by remember(api) { mutableStateOf<Receipt?>(null) }
    var discard by remember(api) { mutableStateOf(false) }
    val picker = rememberLauncherForActivityResult(ActivityResultContracts.OpenMultipleDocuments()) { picked ->
        val combined = (files + picked).distinct()
        if (combined.size > DOCUMENT_FILES) action.message = "1通は" + DOCUMENT_FILES + "ファイルまでです。"
        else files = combined
    }
    LaunchedEffect(files) {
        names = withContext(Dispatchers.IO) { files.associateWith { displayName(context, it) } }
    }
    fun dismiss() {
        if (action.busy) return
        if (files.isNotEmpty() && receipt == null && draft == null) discard = true else close()
    }
    fun accepted(job: Receipt) {
        receipt = job
        draft = null
        files = emptyList()
    }
    /** An upload that reached the clip ledger stays unconfirmed until its own operation ID is checked. */
    suspend fun deliver(next: ClipDraft, send: suspend () -> Receipt) {
        draft = next
        try {
            accepted(send())
        } catch (cancelled: CancellationException) {
            throw cancelled
        } catch (error: Exception) {
            if (journal.pending().none { it.key == next.ticket.key }) draft = null
            throw error
        }
    }
    val active = online && !action.busy

    InPlace("書類を追加", ::dismiss, scroll = false) {
        Column(Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(horizontal = 16.dp, vertical = 8.dp),
            verticalArrangement = Arrangement.spacedBy(8.dp)) {
            ActionStatus(action)
            if (!online) Notice("オフライン")
            val done = receipt
            val unconfirmed = draft
            if (done != null) {
                Text(remoteStates.getValue(done.state), style = MaterialTheme.typography.titleMedium)
                if (done.detail.isNotBlank()) Notice(done.detail)
                done.destination?.let { id ->
                    Button({ open(id) }, enabled = active) { Text("保存した書類を開く") }
                }
                if (done.state in setOf("queued", "running")) OutlinedButton(
                    { action.run { receipt = journal.progress(done.id) } }, enabled = active) { Text("進捗を更新") }
                TextButton({ receipt = null }, enabled = !action.busy) { Text("続けて追加") }
            } else if (unconfirmed != null) {
                if (!action.busy) {
                    Notice("送信結果を確認できません。")
                    Button({
                        action.run {
                            val found = journal.reconcile(unconfirmed.ticket)
                            if (found == null) action.message = "まだ受付されていません。" else accepted(found)
                        }
                    }, enabled = active) { Text("受付を照合") }
                    OutlinedButton({
                        action.run { deliver(unconfirmed) { journal.resend(unconfirmed) } }
                    }, enabled = active) { Text("同じ操作IDで再送") }
                }
            } else {
                Load(api, "archive", fetch = { api.drive() }) { drive ->
                    val archive = drive.archiveId
                    if (archive == null) Notice("Docsに個人書類の保存先がないため、追加できません。")
                    OutlinedButton({ picker.launch(arrayOf("image/*", "application/pdf")) },
                        enabled = active && archive != null) { Text("書類1通分の写真・PDFを選ぶ") }
                    files.forEachIndexed { index, uri ->
                        val name = names[uri] ?: "ファイル"
                        Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                            Text((index + 1).toString(), Modifier.widthIn(min = 24.dp),
                                style = MaterialTheme.typography.titleMedium)
                            Text(name, Modifier.weight(1f), style = MaterialTheme.typography.bodyMedium, maxLines = 3,
                                overflow = TextOverflow.Ellipsis)
                            PageButton(name + "を前へ", !action.busy && index > 0,
                                { files = moved(files, index, -1) }) { Text("↑") }
                            PageButton(name + "を後へ", !action.busy && index < files.lastIndex,
                                { files = moved(files, index, 1) }) { Text("↓") }
                            PageButton(name + "を除外", !action.busy, { files = files - uri }) { Mark("close") }
                        }
                    }
                    Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                        Checkbox(skip, { skip = it }, enabled = !action.busy)
                        Text("文字を読み取らずに保存する")
                    }
                    Button({
                        val target = archive ?: return@Button
                        action.run {
                            val next = api.prepare(files, target, skip)
                            deliver(next) { api.submit(next) }
                        }
                    }, Modifier.fillMaxWidth(), enabled = active && archive != null && files.isNotEmpty()) {
                        Text(if (skip) "保存する" else "OpenAIのデータ共有無料枠で読み取って保存")
                    }
                }
            }
        }
    }
    if (discard) Confirm("選んだファイルの指定を破棄しますか？", "破棄", { discard = false }, close)
}
