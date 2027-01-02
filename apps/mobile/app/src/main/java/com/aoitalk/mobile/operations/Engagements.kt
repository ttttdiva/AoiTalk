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
import androidx.compose.foundation.text.selection.SelectionContainer

private const val OPPORTUNITIES = "/api/operations/opportunities"

internal data class Confirmation(
    val deadline: String = "",
    val materials: String = "",
    val note: String = "",
    val deadlineChecked: Boolean = false,
    val materialsChecked: Boolean = false,
    val personalChecked: Boolean = false,
) {
    fun request(): JSONObject {
        val inputs = materials.lines().map { it.trim().replace(Regex("\\s+"), " ") }
            .filter(String::isNotBlank).distinct()
        require(inputs.size <= 20 && inputs.all { it.length <= 200 } && note.length <= 2000 && deadline.length <= 40)
        return JSONObject()
            .put("delivery_deadline_at", deadline.trim().ifBlank { JSONObject.NULL })
            .put("delivery_deadline_confirmed", deadlineChecked)
            .put("materials_confirmed", materialsChecked)
            .put("identity_confirmed", personalChecked)
            .put("received_materials", JSONArray(inputs))
            .put("note", note.trim())
            .put("resume", true)
    }
}

internal fun readFulfillment(id: String, envelope: JSONObject): JSONObject {
    if (!envelope.flag("success")) throw ProtocolError()
    return envelope.getJSONObject("result").also { row ->
        if (row.required("opportunity_id") != id) throw ProtocolError()
    }
}

@Composable
internal fun Engagements(client: MobileClient, open: (String) -> Unit, close: () -> Unit) {
    var archived by remember(client) { mutableStateOf(false) }
    var page by remember { mutableIntStateOf(0) }
    var selected by remember { mutableStateOf<String?>(null) }
    val online by client.online.collectAsStateWithLifecycle()
    val action = rememberAction(client)
    selected?.let { id ->
        key(id) { Fulfillment(client, id, archived, open) { selected = null; action.refresh() } }
        return
    }
    Column(Modifier.fillMaxSize()) {
        PageTitle("CrowdWorks", close) { action.refresh() }
        Choices {
            FilterChip(!archived, { archived = false; page = 0 }, { Text("受注済み") })
            FilterChip(archived, { archived = true; page = 0 }, { Text("整理済み") })
        }
        if (!online) Notice("案件は接続中のみ確認できます。")
        Load(client, archived, page, online, action.revision, fetch = {
            val query = mapOf("status" to if (archived) "archived" else "contract_accepted",
                "limit" to "50", "offset" to (page * 50).toString())
            client.get(OPPORTUNITIES, query).array().objects().onEach {
                it.required("id")
                if (it.stringOrNull("owner_user_id")?.let { owner -> owner != client.userId } == true) throw ProtocolError()
            }
        }) { rows ->
            LazyColumn(Modifier.fillMaxSize()) {
                if (rows.isEmpty()) item { Notice("該当する案件はありません。") }
                items(rows) { row ->
                    ItemRow(row.label("title"), stamp(row.stringOrNull("updated_at")),
                        if (archived) "整理済み" else "開始前確認") { selected = row.required("id") }
                }
                item {
                    Choices {
                        if (page > 0) TextButton({ page-- }) { Text("前の50件") }
                        if (rows.size == 50) TextButton({ page++ }) { Text("次の50件") }
                    }
                }
            }
        }
    }
}

@Composable
internal fun Fulfillment(
    client: MobileClient, id: String, archived: Boolean, open: (String) -> Unit, close: () -> Unit,
) {
    val online by client.online.collectAsStateWithLifecycle()
    val action = rememberAction(client, id)
    val path = "/api/marketplace/crowdworks/opportunities/" + segment(id) + "/fulfillment"
    var dialog by remember { mutableStateOf(false) }
    var confirmSubmission by remember { mutableStateOf(false) }
    // Field values are in memory only and survive a failed POST or a reload.
    var draft by remember(client, id) { mutableStateOf<Confirmation?>(null) }
    BackHandler { if (!action.busy) close() }
    Column(Modifier.fillMaxSize()) {
        PageTitle("開始前の確認", { if (!action.busy) close() }) { if (!action.busy) action.refresh() }
        ActionStatus(action)
        if (!online) Notice("オフライン")
        Load(client, id, online, action.revision, fetch = {
            readFulfillment(id, client.get(path).obj())
        }) { row ->
            val previous = row.optJSONObject("confirmation")
            val form = draft ?: Confirmation(
                materials = previous?.strings("received_materials").orEmpty().joinToString("\n"),
                note = previous?.label("note").orEmpty(),
                deadlineChecked = previous?.opt("delivery_deadline_confirmed") == true,
                materialsChecked = previous?.opt("materials_confirmed") == true,
                personalChecked = previous?.opt("identity_confirmed") == true,
            )
            val editable = online && !action.busy
            Sheet {
                Section(row.label("title").ifBlank { "受注案件" })
                Text(listOf(row.label("workflow_stage"), stateName(row.label("fulfillment_card_status")))
                    .filter(String::isNotBlank).joinToString("  ·  "))
                val reasons = (row.rows("blocking") + row.optJSONObject("preflight")?.rows("blocking").orEmpty())
                    .map { it.label("message") } + row.label("fulfillment_blocked_reason")
                reasons.distinct().filter(String::isNotBlank).forEach { Notice(it) }
                row.stringOrNull("question")?.let { Notice(it) }
                val conditions = row.optJSONObject("conditions")
                if (conditions == null) Notice("開始条件の確認結果がありません。")
                conditions?.optJSONObject("deadline")?.let { deadline ->
                    Section("契約上の納期")
                    val status = when (deadline.label("status")) {
                        "ok" -> "確認済み"
                        "passed" -> "期限を過ぎています"
                        "unconfirmed" -> "未確認"
                        else -> "要確認"
                    }
                    Text(deadline.label("delivery_deadline_at", "delivery_estimate").ifBlank { "日付なし" } + "  ·  " + status)
                    val source = when (deadline.label("source")) {
                        "contract_page" -> "契約ページ"
                        "listing_body" -> "案件ページ"
                        "human" -> "本人の入力"
                        else -> deadline.label("source").ifBlank { "未確認" }
                    }
                    Text("根拠　" + source)
                    deadline.stringOrNull("evidence")?.let { SelectionContainer { Text(it) } }
                }
                conditions?.optJSONObject("ai_usage")?.let {
                    Section("AI の利用条件")
                    Text(it.label("status"))
                    Text(it.label("evidence").ifBlank { "根拠の記載なし" })
                }
                conditions?.optJSONObject("materials")?.let {
                    Section("顧客からの素材")
                    Text("必要　" + it.strings("required").joinToString("、").ifEmpty { "未指定" })
                    Text("受領済み　" + it.strings("received").joinToString("、").ifEmpty { "なし" })
                    it.stringOrNull("note")?.let { note -> Text(note) }
                }
                conditions?.optJSONObject("personal_info")?.let {
                    Section("個人情報")
                    Text(when (it.opt("required")) { true -> "必要"; false -> "不要"; else -> "未確認" })
                    Text(it.strings("items").joinToString("、"))
                    if (it.opt("required") == true && it.opt("profile_present") != true) Notice("必要な情報が未登録です。")
                }
                (row.stringOrNull("fulfillment_chat_id") ?: row.stringOrNull("fulfillment_card_id"))?.let {
                    OutlinedButton({ open("work/" + it) }) { Text("制作のチャットを開く") }
                }
                if (!archived) {
                    Section("確認内容を記録")
                    TextFieldLine("納期（YYYY-MM-DD、変更時のみ）", form.deadline, { draft = form.copy(deadline = it) }, enabled = editable)
                    ToggleLine("納期を確認した", form.deadlineChecked, editable) { draft = form.copy(deadlineChecked = it) }
                    TextFieldLine("受領済み素材（1行に1件）", form.materials, { draft = form.copy(materials = it) }, 3, editable)
                    ToggleLine("必要な素材を確認した", form.materialsChecked, editable) { draft = form.copy(materialsChecked = it) }
                    ToggleLine("本人確認に必要な情報を用意した", form.personalChecked, editable) { draft = form.copy(personalChecked = it) }
                    TextFieldLine("メモ", form.note, { draft = form.copy(note = it) }, 3, editable)
                    val payload = runCatching { form.request() }.getOrNull()
                    if (payload == null) Notice("素材は各200文字で20件、メモは2,000文字、納期は40文字までです。")
                    Button({ confirmSubmission = true }, enabled = editable && payload != null) { Text("確認を記録して続行") }
                    if (confirmSubmission) Confirm(
                        "確認を記録", "条件がそろっている場合は、止まっているチャットを再開します。", "記録する",
                        { confirmSubmission = false },
                    ) {
                        if (payload != null) action.run {
                            if (!client.online.value) throw ProtocolError()
                            val response = client.send("POST", path + "-confirmation", payload).obj()
                            if (!response.flag("success")) throw ProtocolError()
                            val resumed = response.getJSONObject("result").flag("resumed")
                            draft = null
                            action.refresh(if (resumed) "記録してチャットを再開しました。" else "記録済み")
                        }
                    }
                }
                OutlinedButton({ dialog = true }, enabled = editable) { Text(if (archived) "一覧に戻す" else "案件を整理") }
            }
            if (dialog) Confirm(
                if (archived) "一覧に戻す" else "案件を整理",
                row.label("title").ifBlank { "受注案件" },
                if (archived) "戻す" else "整理", { dialog = false },
            ) {
                action.run {
                    if (!client.online.value) throw ProtocolError()
                    client.send("POST", OPPORTUNITIES + "/" + segment(id) + if (archived) "/restore" else "/archive")
                    close()
                }
            }
        }
    }
}
