package com.aoitalk.mobile.docs

import android.net.Uri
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
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import androidx.compose.ui.window.Dialog
import androidx.compose.ui.window.DialogProperties
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.aoitalk.mobile.*
import kotlinx.coroutines.CancellationException
import org.json.JSONArray
import org.json.JSONObject

private enum class ClipTab(val title: String) {
    Create("新規"), Progress("取り込み履歴"), Ledger("台帳・要確認"), Recovery("受付照合・旧版"),
}

@Composable
internal fun ClipScreen(
    client: MobileClient,
    target: Node?,
    close: () -> Unit,
    incoming: SharedClip? = null,
    consumed: (SharedClip) -> Unit = {},
    open: (String) -> Unit,
) {
    val context = LocalContext.current.applicationContext
    val online by client.online.collectAsStateWithLifecycle()
    val access by client.permissionRevision.collectAsStateWithLifecycle()
    val state by LocalLifecycleOwner.current.lifecycle.currentStateFlow.collectAsState()
    val foreground = state == androidx.lifecycle.Lifecycle.State.RESUMED
    val initial = remember(client) { client.permissionRevision.value }
    val journal = remember(client, context) { ClipJournal(client, context) }
    val act = rememberAction(client)
    var tab by remember { mutableStateOf(ClipTab.Create) }
    var text by remember { mutableStateOf("") }
    var documents by remember { mutableStateOf<List<Uri>>(emptyList()) }
    var detailed by remember { mutableStateOf(false) }
    var high by remember { mutableStateOf(false) }
    var skip by remember { mutableStateOf(false) }
    var research by remember { mutableStateOf(false) }
    var here by remember { mutableStateOf(target != null) }
    var discard by remember { mutableStateOf(false) }
    var receipt by remember { mutableStateOf<Receipt?>(null) }
    var checking by remember { mutableStateOf<ClipTicket?>(null) }
    val picker = rememberLauncherForActivityResult(ActivityResultContracts.OpenMultipleDocuments()) { uris ->
        val combined = (documents + uris).distinct()
        if (combined.size > CLIP_ATTACHMENTS) act.message = "添付ファイルは32件までです。"
        else documents = combined
    }

    // Shared content waits while a submission is running or unconfirmed: accepting that one clears the form.
    LaunchedEffect(incoming, checking, act.busy, access) {
        val share = incoming ?: return@LaunchedEffect
        if (checking != null || act.busy || access != initial) return@LaunchedEffect
        val combined = (documents + share.uris.map(Uri::parse)).distinct()
        text = joinClipText(text, share.text)
        documents = combined.take(CLIP_ATTACHMENTS)
        tab = ClipTab.Create
        act.message = when {
            combined.size > CLIP_ATTACHMENTS -> "添付ファイルは32件までです。超えた分は追加していません。"
            share.skipped > 0 -> "取り込めないファイルが" + share.skipped + "件ありました。"
            else -> null
        }
        consumed(share)
    }

    fun dismiss() {
        if (act.busy) return
        if (text.isNotEmpty() || documents.isNotEmpty()) discard = true else close()
    }

    fun accepted(job: Receipt) {
        if (checking != null) {
            text = ""
            documents = emptyList()
            research = false
            checking = null
        }
        receipt = job
        tab = ClipTab.Progress
        act.refresh("取り込みの受付を確認しました。")
    }

    com.aoitalk.mobile.InPlace(null, ::dismiss, bar = false, scroll = false) {
        Surface(Modifier.fillMaxSize(), shape = MaterialTheme.shapes.medium) {
            Column(Modifier.fillMaxSize().systemBarsPadding().imePadding().padding(horizontal = 14.dp)) {
                ToolRow("クリップ取り込み", "閉じる", ::dismiss)
                if (access != initial) {
                    Notice("権限が変更されました。閉じてからもう一度開いてください。")
                    return@Column
                }
                Actions {
                    ClipTab.entries.forEach { item ->
                        FilterChip(item == tab, { tab = item; act.message = null }, { Text(item.title) },
                            enabled = !act.busy)
                    }
                }
                ActionStatus(act)
                if (!online) Notice("オンラインに戻ってから操作してください。自動送信しません。")
                val active = !act.busy && online && foreground
                when (tab) {
                    ClipTab.Create -> Sheet {
                        if (checking != null) {
                            Notice("送信結果を確認できません。「受付照合・旧版」で同じ操作IDを確認してください。")
                            if (incoming != null) Notice("共有された内容は、照合が終わると入力欄に追加します。")
                            TextButton({ tab = ClipTab.Recovery }) { Text("照合画面を開く") }
                            return@Sheet
                        }
                        TextFieldLine("取り込むURLまたは文章", text, { text = it }, 5, !act.busy)
                        if (target != null) {
                            Choice("「" + target.label() + "」の下に保存", here, !act.busy) { here = it }
                        }
                        if (!here) Notice("設定済みの保存先から自動判定します。")
                        Actions {
                            OutlinedButton({ picker.launch(arrayOf("*/*")) }, enabled = active) { Text("ファイルを追加") }
                            if (documents.isNotEmpty()) TextButton({ documents = emptyList() }, enabled = !act.busy) {
                                Text("添付 " + documents.size + "件を外す")
                            }
                        }
                        Choice("詳しく整理する", detailed, !act.busy) { detailed = it }
                        Choice("高精度で取り込む", high, !act.busy) { high = it }
                        Choice("添付画像をモデルに送らない", skip, !act.busy) { skip = it }
                        Choice("外部検索による追加調査を許可", research, !act.busy) { research = it }
                        Notice("入力URLは追加調査の設定にかかわらず取得します。")
                        if (text.codePointCount(0, text.length) > 100_000) Notice("本文は100,000文字までです。")
                        Button({
                            val destination = if (here) target else null
                            act.run {
                                client.requireLegacyActor()
                                if (destination != null) {
                                    val page = client.browse(destination.id, destination.project)
                                    if (page.offline || page.parent?.add != true) throw RequestError(403)
                                }
                                val uploads = JSONArray()
                                for (uri in documents) {
                                    val file = client.upload("$DOCS/ingest/uploads", uri, "files").rows("uploads").single()
                                    uploads.put(privateId(file.stringOrNull("upload_id")) ?: throw ProtocolError())
                                }
                                val data = JSONObject().put("source", text).put("upload_ids", uploads)
                                    .put("target_node_id", destination?.id ?: JSONObject.NULL)
                                    .put("skip_image_recognition", skip).put("enable_external_research", research)
                                    .put("quality", if (high) "high" else "auto")
                                    .put("detail_level", if (detailed) "detailed" else "brief")
                                val key = ticketFor(newId(), client.userId, client.server, data, null, destination?.project)
                                checking = key
                                try {
                                    accepted(journal.submit(ClipDraft(key, data)))
                                } catch (cancelled: CancellationException) {
                                    throw cancelled
                                } catch (error: Exception) {
                                    if (journal.pending().none { it.key == key.key }) checking = null
                                    throw error
                                }
                            }
                        }, Modifier.fillMaxWidth(), enabled = active && (text.isNotBlank() || documents.isNotEmpty()) &&
                            text.codePointCount(0, text.length) <= 100_000) { Text("取り込む") }
                    }
                    ClipTab.Progress -> if (online && foreground) {
                        ToolRow("直近50件", "一覧を更新") { if (!act.busy) act.refresh() }
                        val result = receipt
                        if (result != null) JobRow(result, active, { act.run { receipt = journal.progress(result.id) } }) {
                            if (text.isBlank() && documents.isEmpty()) open(it) else act.message = "新規の入力を閉じてから開いてください。"
                        }
                        Load(journal, act.revision, fetch = { journal.history() }) { all ->
                            LazyColumn {
                                if (all.isEmpty() && result == null) item { Notice("取り込み履歴はありません。") }
                                items(all.filterNot { it.id == result?.id }, key = { it.id }) { job ->
                                    JobRow(job, active, { act.run { receipt = journal.progress(job.id) } }) {
                                        if (text.isBlank() && documents.isEmpty()) open(it) else act.message = "新規の入力を閉じてから開いてください。"
                                    }
                                }
                            }
                        }
                    }
                    ClipTab.Ledger -> if (online && foreground) {
                        IntakeTab(client, act, active) {
                            if (text.isBlank() && documents.isEmpty()) open(it) else act.message = "新規の入力を閉じてから開いてください。"
                        }
                    }
                    ClipTab.Recovery -> if (online && foreground) {
                        Recovery(journal, act) { job, key ->
                            if (checking?.key == key) accepted(job)
                            else { receipt = job; tab = ClipTab.Progress; act.refresh() }
                        }
                    }
                }
            }
        }
    }
    if (discard) Confirm("入力した原稿を破棄しますか？ 受付結果の照合情報は残ります。", "破棄", { discard = false }, close)
}

@Composable
private fun Choice(label: String, value: Boolean, enabled: Boolean, change: (Boolean) -> Unit) {
    Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
        Checkbox(value, change, enabled = enabled)
        Text(label)
    }
}

@Composable
private fun JobRow(job: Receipt, active: Boolean, check: () -> Unit, open: (String) -> Unit) {
    Column(Modifier.fillMaxWidth().padding(vertical = 6.dp)) {
        Text(dateLabel(job.whenCreated) + "　" + remoteStates.getValue(job.state), style = MaterialTheme.typography.titleSmall)
        if (job.detail.isNotBlank()) Notice(job.detail)
        if (job.destination != null) TextButton({ open(job.destination) }, enabled = active) {
            Text(job.name.ifBlank { "保存先を開く" })
        }
        if (job.state in setOf("queued", "running")) OutlinedButton(check, enabled = active) { Text("進捗を更新") }
        HorizontalDivider()
    }
}

@Composable
private fun Recovery(journal: ClipJournal, action: Action, accepted: (Receipt, String) -> Unit) {
    var selected by remember { mutableStateOf<PreviousClip?>(null) }
    var recovered by remember { mutableStateOf<ClipDraft?>(null) }
    var confirm by remember { mutableStateOf(false) }
    val entry = selected
    val draft = recovered
    if (entry != null && draft != null) {
        Sheet {
            ToolRow("旧版の原稿", "戻る") { if (!action.busy) { recovered = null; selected = null } }
            SelectionContainer { Text(draft.data.text("source")) }
            if (draft.ticket.uploads.isNotEmpty()) Notice("添付 " + draft.ticket.uploads.size + "件")
            Notice(if (draft.ticket.target == null) "設定済みの保存先を使用します。" else "以前指定したページの下に保存します。")
            if (draft.data.opt("enable_external_research") == true) Notice("外部検索による追加調査が有効です。")
            if (entry.mayResume) {
                Button({ confirm = true }, enabled = !action.busy) { Text("この原稿を同じ操作IDで再開") }
            } else Notice("端末内処理用の原稿は、サーバーに送信しません。")
        }
        if (confirm) Confirm("旧版の保存先と設定で、この原稿を取り込みますか？", "再開", { confirm = false }) {
            action.run { accepted(journal.submit(draft, entry), entry.key) }
        }
        return
    }
    Load(journal, action.revision, fetch = { journal.pending() to journal.archive() }) { (pending, archive) ->
        LazyColumn(contentPadding = PaddingValues(bottom = 20.dp)) {
            item {
                Notice("送信結果が不明な操作は、同じIDで照合します。確認だけでは原稿を送信しません。")
                if (pending.isEmpty() && archive.items.isEmpty()) Notice("照合待ちの操作はありません。")
                if (archive.hidden > 0) Notice("所有者や送信先を確認できない旧版の " + archive.hidden + " 件は原本に残しています。")
            }
            items(pending, key = { "new:" + it.key }) { ticket ->
                ToolRow("受付未確認　" + ticket.key.take(8), "照合") {
                    action.run {
                        val result = journal.reconcile(ticket)
                        if (result == null) action.message = "受付または権限を確認できません。再送はしていません。"
                        else accepted(result, ticket.key)
                    }
                }
            }
            items(archive.items.filterNot { row -> pending.any { it.key == row.key } }, key = { "old:" + it.id }) { row ->
                ToolRow("旧版　" + dateLabel(row.created), if (row.state == "local_pending") "原稿を確認" else "照合") {
                    action.run {
                        val result = journal.inspect(row)
                        when {
                            result.receipt != null -> accepted(result.receipt, row.key)
                            result.draft != null -> { selected = row; recovered = result.draft }
                            else -> action.message = "受付または権限を確認できません。再送はしていません。"
                        }
                    }
                }
            }
        }
    }
}
