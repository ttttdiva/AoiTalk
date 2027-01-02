package com.aoitalk.mobile.docs

import androidx.activity.compose.BackHandler
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import com.aoitalk.mobile.*
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import org.json.JSONArray
import org.json.JSONObject

private const val PENDING = "docs.roster.pending"
private const val ROSTER = "$DOCS/event-monitor-roster"
private val noteLock = Mutex()

internal fun rosterBody(op: String, instance: String?, args: JSONObject = JSONObject()): JSONObject {
    require(op == "status" || !instance.isNullOrBlank())
    return JSONObject().put("action", op).put("args", args).put("instance_id", instance)
}

private suspend fun MobileClient.roster(op: String, instance: String?, args: JSONObject = JSONObject()): Any =
    send("POST", ROSTER, rosterBody(op, instance, args)).obj().get("data")

private suspend fun MobileClient.acceptNote(envelope: JSONObject) {
    try {
        send("POST", ROSTER, envelope).obj().get("data")
    } catch (failure: RequestError) {
        if (failure.code in setOf("conflict", "invalid_request", "not_found", "forbidden", "disabled",
                "guard_unsupported", "instance_mismatch")) writeLocal(PENDING, null)
        throw failure
    }
    writeLocal(PENDING, null)
}

internal suspend fun MobileClient.submitNote(instance: String, args: JSONObject) = noteLock.withLock {
    check(readLocal(PENDING) == null)
    val envelope = rosterBody("upsert_note", instance, args)
    writeLocal(PENDING, envelope)
    acceptNote(envelope)
}

// Never send a new mutation key when the first reply was lost. A different
// account has a different local store namespace, and a different instance cannot retry.
internal suspend fun MobileClient.checkNote(instance: String, resend: Boolean): Boolean = noteLock.withLock {
    val pending = readLocal(PENDING) ?: return@withLock true
    check(pending.str("action") == "upsert_note" && pending.str("instance_id") == instance)
    val key = pending.getJSONObject("args").text("operation_id")
    val result = roster("operation_status", instance, JSONObject().put("operation_id", key)) as? JSONObject
        ?: throw ProtocolError()
    when {
        result.str("state") == "committed" -> writeLocal(PENDING, null)
        !resend -> return@withLock false
        else -> acceptNote(pending)
    }
    true
}

@Composable
internal fun Roster(client: MobileClient, show: (String) -> Unit) {
    var id by remember { mutableStateOf<String?>(null) }
    var query by remember { mutableStateOf("") }
    var applied by remember { mutableStateOf("") }
    var offset by remember { mutableIntStateOf(0) }
    var unresolved by remember { mutableStateOf(false) }
    var pending by remember { mutableStateOf<JSONObject?>(null) }
    val action = rememberAction(client)
    BackHandler(id != null || unresolved) {
        if (!action.busy) {
            if (id != null) id = null else unresolved = false
        }
    }
    ActionStatus(action)
    Load(client, fetch = {
        pending = client.readLocal(PENDING)
        (client.roster("status", null) as JSONObject).text("instance_id")
    }) { instance ->
        if (pending != null) {
            Notice("保存結果が未確定のメモがあります。")
            fun recover(resend: Boolean) {
                action.run {
                    try {
                        if (client.checkNote(instance, resend)) action.refresh("保存結果を確認しました。")
                        else action.message = "保存結果が未確認です。"
                    } finally {
                        pending = client.readLocal(PENDING)
                    }
                }
            }
            Actions {
                OutlinedButton({ recover(false) }, enabled = !action.busy) { Text("結果を照合") }
                TextButton({ recover(true) }, enabled = !action.busy) { Text("同じ操作を再送") }
            }
        }
        val selected = id
        if (selected != null) {
            ToolRow("アカウント", "一覧へ") { if (!action.busy) id = null }
            Load(instance, selected, action.revision, fetch = {
                client.roster("get_account", instance, JSONObject().put("account_id", selected)) as JSONObject
            }) { detail ->
                RosterAccount(detail, action, pending != null, { args ->
                    action.run {
                        try {
                            client.submitNote(instance, args)
                            action.refresh("メモを保存しました。")
                        } finally {
                            pending = client.readLocal(PENDING)
                        }
                    }
                }) {
                    action.run {
                        val result = client.roster("ensure_reference", instance, JSONObject().put("account_id", selected))
                        show((result as JSONObject).text("node_id"))
                    }
                }
            }
        } else {
            TextFieldLine("アカウントを検索", query, { query = it })
            Actions {
                Button({ offset = 0; applied = query; unresolved = false; action.refresh() }) { Text("検索") }
                TextButton({ offset = 0; unresolved = !unresolved }) { Text(if (unresolved) "一覧へ" else "未解決の項目") }
            }
            Load(instance, applied, offset, unresolved, action.revision, fetch = {
                val args = JSONObject().put("limit", 30).put("offset", offset)
                if (unresolved) client.roster("unresolved", instance, args)
                else client.roster("search", instance, args.put("query", applied))
            }) { result ->
                LazyColumn {
                    if (result is JSONArray) {
                        if (result.length() == 0) item { Notice("該当するアカウントはありません。") }
                        items(result.objects()) { account ->
                            ItemRow(account.label("display_name", "public_name", "handle"),
                                "@" + account.str("handle") + "　" + account.str("platform")) { id = account.text("id") }
                        }
                    } else if (result is JSONObject) {
                        listOf("relations" to "関係", "manual_notes" to "メモ", "csv_conflicts" to "名称の競合").forEach { (name, title) ->
                            item { Heading(title) }
                            items(result.list(name)) { record ->
                                ItemRow(record.label("text", "desired_name", "kind"), record.label("quote", "url", "handle_key")) {
                                    id = record.label("account_id", "source_id")
                                }
                            }
                        }
                    }
                    item {
                        Actions {
                            if (offset > 0) TextButton({ offset -= 30 }) { Text("前へ") }
                            if ((result is JSONArray && result.length() == 30) || (result is JSONObject &&
                                    listOf("relations", "manual_notes", "csv_conflicts").any { result.list(it).size == 30 })) {
                                TextButton({ offset += 30 }) { Text("次へ") }
                            }
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun RosterAccount(
    detail: JSONObject, action: Action, pending: Boolean, submit: (JSONObject) -> Unit, reference: () -> Unit,
) {
    val account = detail.getJSONObject("account")
    var noteId by remember(detail) { mutableStateOf<String?>(null) }
    var note by remember(detail) { mutableStateOf("") }
    var url by remember(detail) { mutableStateOf("") }
    var quote by remember(detail) { mutableStateOf("") }
    var date by remember(detail) { mutableStateOf("") }
    var state by remember(detail) { mutableStateOf("user_confirmed") }
    val enabled = !pending && !action.busy
    Sheet {
        Heading(account.label("display_name", "public_name", "handle"))
        Text("@" + account.str("handle") + "　" + account.str("platform"))
        OutlinedButton(reference, enabled = !action.busy) { Text("Docsの参照を作成して開く") }
        detail.list("relations").forEach { relation ->
            Text(relation.str("kind") + " ・ " + relation.str("state"))
        }
        val evidence = detail.list("evidence").associateBy { it.str("id") }
        for (row in detail.list("notes")) {
            val source = evidence[row.str("evidence_id")]
            Text(row.str("text"))
            if (source != null) Text(listOf(source.str("quote"), source.str("url"), source.str("source_date"))
                .filter { it.isNotEmpty() }.joinToString("\n"), style = MaterialTheme.typography.bodySmall)
            if (row.str("author") == "user") TextButton({
                noteId = row.text("id")
                note = row.text("text")
                state = row.text("state")
                url = source?.str("url").orEmpty()
                quote = source?.str("quote").orEmpty()
                date = source?.str("source_date").orEmpty()
            }, enabled = enabled) { Text("メモを訂正") }
            HorizontalDivider()
        }
        TextFieldLine(if (noteId == null) "新しいメモ" else "メモを訂正", note, { note = it }, 3, enabled)
        TextFieldLine("出典URL", url, { url = it }, enabled = enabled)
        TextFieldLine("引用", quote, { quote = it }, 2, enabled)
        TextFieldLine("出典日（YYYY-MM-DD）", date, { date = it }, enabled = enabled)
        OptionPicker("状態", state, listOf("user_confirmed" to "確認済み", "unresolved" to "未解決", "rejected" to "却下")) {
            if (enabled) state = it
        }
        Button({
            val args = JSONObject().put("operation_id", newId()).put("account_id", account.text("id"))
                .put("expected_revision", account.getLong("revision")).put("text", note).put("state", state)
                .put("url", url.trim().takeIf { it.isNotBlank() } ?: JSONObject.NULL)
                .put("quote", quote.trim().takeIf { it.isNotBlank() } ?: JSONObject.NULL)
                .put("source_date", date.trim().takeIf { it.isNotBlank() } ?: JSONObject.NULL)
                .put("note_id", noteId)
            submit(args)
        }, enabled = enabled && note.isNotBlank(), modifier = Modifier.fillMaxWidth().heightIn(min = 48.dp)) {
            Text("メモを保存")
        }
    }
}
