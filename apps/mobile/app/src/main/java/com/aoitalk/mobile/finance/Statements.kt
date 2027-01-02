package com.aoitalk.mobile.finance

import android.content.ContentResolver
import android.net.Uri
import android.provider.OpenableColumns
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
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import com.aoitalk.mobile.*
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject
import java.time.LocalDate
import java.util.Base64
import java.util.UUID

private const val IMPORTS = "/api/personal-finance/imports"
private val statuses = mapOf("new" to "新規", "possible_duplicate" to "重複の可能性", "likely_duplicate" to "重複候補",
    "registered" to "登録済み", "already_registered" to "別の取込で登録済み", "needs_review" to "要修正",
    "excluded" to "除外")
private val formats = listOf("auto" to "自動判定", "mf_me_csv" to "マネーフォワード ME", "moneytree_csv" to "Moneytree")

internal fun operationKey() = "mob-" + UUID.randomUUID().toString()

/** Statement contents and selections are short-lived. Nothing is sent by the picker itself. */
private suspend fun selectCsv(resolver: ContentResolver, uri: Uri): Pair<String, Uri> = withContext(Dispatchers.IO) {
    require(uri.scheme == ContentResolver.SCHEME_CONTENT)
    val name = resolver.query(uri, arrayOf(OpenableColumns.DISPLAY_NAME), null, null, null)?.use {
        if (it.moveToFirst()) it.getString(0) else null
    }?.takeIf { it.isNotEmpty() } ?: "statement.csv"
    require(name.length <= 255 && name.none { it.isISOControl() || it == '/' || it == '\\' })
    name to uri
}

internal fun selection(line: Int, values: JSONObject, duplicate: Boolean): JSONObject {
    require(line > 0 && LocalDate.parse(values.text("occurred_on")).toString() == values.text("occurred_on"))
    require(values.text("kind") in setOf("expense", "income") && values.text("currency").matches(Regex("[A-Z]{3}")))
    val amount = values.get("amount_minor")
    require((amount is Int || amount is Long) && (amount as Number).toLong() in 1..9007199254740991L)
    require(values.text("account_alias").trim().length in 1..64)
    val row = JSONObject()
    for (key in listOf("occurred_on", "kind", "amount_minor", "currency", "account_alias", "category", "description", "memo")) {
        val raw = values.opt(key)
        val value = if (raw is String) raw.trim().takeIf { it.isNotEmpty() } else raw
        row.put(key, value ?: JSONObject.NULL)
    }
    return JSONObject().put("line_no", line).put("row", row).put("duplicate_confirmed", duplicate)
}

internal fun registration(batch: String, selection: List<JSONObject>, preview: JSONObject, key: String): JSONObject {
    require(preview.text("batch_ref") == batch && selection.size in 1..500)
    val rows = preview.getJSONArray("rows").objects()
    val byLine = selection.associateBy { it.getInt("line_no") }
    require(byLine.size == selection.size && rows.size == byLine.size &&
        rows.map { it.getInt("line_no") }.toSet() == byLine.keys)
    for (row in rows) {
        val original = byLine.getValue(row.getInt("line_no"))
        require(row.opt("duplicate_required") == false ||
            row.opt("duplicate_confirmed") == true && original.opt("duplicate_confirmed") == true)
    }
    return JSONObject().put("selections", JSONArray(selection)).put("owner_confirmed", true)
        .put("confirmation_digest", preview.text("confirmation_digest")).put("idempotency_key", key)
}

internal fun receiptCommand(
    batch: String, line: Int, candidate: String, preview: JSONObject, key: String,
): JSONObject {
    require(preview.text("batch_ref") == batch && preview.getInt("line_no") == line)
    require(preview.opt("effective_amount_change") == false)
    return JSONObject().put("receipt_candidate_ref", candidate).put("owner_confirmed", true)
        .put("confirmed_digest", preview.text("confirmed_digest")).put("idempotency_key", key)
}

@Composable
internal fun ImportCsv(client: MobileClient, open: (String) -> Unit, close: () -> Unit) {
    val context = LocalContext.current
    val action = rememberAction()
    var selected by remember { mutableStateOf<Pair<String, Uri>?>(null) }
    var paste by remember { mutableStateOf("") }
    var provider by remember { mutableStateOf("auto") }
    var account by remember { mutableStateOf("") }
    var mapping by remember { mutableStateOf<JSONObject?>(null) }
    val choices = remember { mutableStateMapOf<String, String>() }
    val key = remember(selected, paste, provider, account, choices.toMap()) { operationKey() }
    val picker = rememberLauncherForActivityResult(ActivityResultContracts.OpenDocument()) { uri ->
        if (uri != null) action.run {
            val contents = selectCsv(context.contentResolver, uri)
            paste = ""
            selected = contents
            mapping = null
            choices.clear()
        }
    }
    BackHandler { if (!action.busy) close() }
    Sheet {
        ToolRow("CSV を取り込む", "戻る") { if (!action.busy) close() }
        OutlinedButton({ picker.launch(arrayOf("text/*", "application/csv", "application/vnd.ms-excel")) },
            enabled = !action.busy) { Text("CSV ファイルを選択") }
        if (selected == null) {
            TextFieldLine("または CSV を貼り付け", paste, { paste = it; mapping = null; choices.clear() }, 4, !action.busy)
        } else ItemRow(selected!!.first, "選択を解除") { if (!action.busy) { selected = null; choices.clear(); mapping = null } }
        OptionPicker("形式", provider, formats) { if (!action.busy) { provider = it; mapping = null; choices.clear() } }
        TextFieldLine("既定の口座名（任意）", account, { account = it }, enabled = !action.busy)
        mapping?.let { data ->
            Heading("列の対応")
            val headers = data.getJSONArray("headers")
            val missing = data.getJSONArray("missing_fields")
            repeat(missing.length()) { i ->
                val field = missing.getString(i)
                OptionPicker(field, choices[field].orEmpty(), List(headers.length()) {
                    headers.getString(it) to headers.getString(it)
                }) { choices[field] = it }
            }
        }
        ActionStatus(action)
        Button({
            action.run {
                val uri = selected?.second
                val payload = JSONObject().put("file_name", selected?.first ?: "statement.csv").put("provider", provider)
                    .put("idempotency_key", key)
                if (account.isNotBlank()) payload.put("default_account_alias", account.trim())
                if (choices.isNotEmpty()) {
                    val map = mapping?.optJSONObject("column_map") ?: JSONObject()
                    choices.forEach { (field, column) -> map.put(field, column) }
                    payload.put("column_map", map)
                }
                val result = if (uri != null) {
                    val fields = payload.keys().asSequence().associateWith { payload.get(it).toString() }
                    client.upload(IMPORTS, uri, "content_base64", fields).obj()
                } else {
                    payload.put("content_base64", withContext(Dispatchers.Default) {
                        Base64.getEncoder().encodeToString(paste.toByteArray())
                    })
                    client.send("POST", IMPORTS, payload).obj()
                }
                if (result.opt("needs_mapping") == true) mapping = result
                else open(result.text("batch_ref"))
            }
        }, enabled = !action.busy && (selected != null || paste.isNotBlank()) && account.length <= 64) {
            Text("サーバーに送信して重複と内容を確認")
        }
    }
}

@Composable
internal fun ImportReview(client: MobileClient, batch: String, close: () -> Unit) {
    val base = "$IMPORTS/" + segment(batch)
    val action = rememberAction(batch)
    val chosen = remember(batch) { mutableStateMapOf<Int, JSONObject>() }
    var offset by remember(batch) { mutableIntStateOf(0) }
    var focused by remember { mutableStateOf<JSONObject?>(null) }
    var preview by remember { mutableStateOf<JSONObject?>(null) }
    var filter by remember { mutableStateOf("") }
    val selected = chosen.toSortedMap().values.toList()
    fun leave() {
        when {
            action.busy -> return
            focused != null -> focused = null
            preview != null -> preview = null
            else -> close()
        }
    }
    BackHandler { leave() }
    focused?.let { item ->
        val number = item.getInt("line_no")
        ReviewLine(client, base, batch, item, chosen[number], ::leave,
            select = { selection -> chosen[number] = selection; focused = null },
            reload = { chosen.remove(number); focused = null; action.refresh() })
        return
    }
    preview?.let { approved ->
        val key = remember(approved) { operationKey() }
        val payload = runCatching { registration(batch, selected, approved, key) }.getOrNull()
        Column {
            ToolRow("台帳への登録確認", "戻る", ::leave)
            ActionStatus(action)
            if (payload == null) Notice("重複または選択内容が未確認です。")
            Button({
                action.run {
                    val result = client.send("POST", "$base/register", requireNotNull(payload)).obj()
                    val receipts = result.getJSONArray("results").objects()
                    require(result.opt("batch_ref") == batch && receipts.size == chosen.size &&
                        receipts.map { it.getInt("line_no") }.toSet() == chosen.keys && receipts.all { it.stringOrNull("row_ref") != null })
                    chosen.clear()
                    preview = null
                    action.refresh(receipts.size.toString() + " 件を登録しました。")
                }
            }, enabled = !action.busy && payload != null) { Text("内容を確認して " + chosen.size + " 件を登録") }
            LazyColumn {
                items(approved.rows("rows")) { item ->
                    val row = item.getJSONObject("row")
                    ItemRow(entryTitle(row), row.label("occurred_on") + "　" + row.label("account_alias"),
                        row.label("description", "category"))
                }
            }
        }
        return
    }
    Column {
        ToolRow("取込明細", "閉じる", ::leave)
        ActionStatus(action)
        Load(batch, action.revision, offset, filter, fetch = {
            val params = mutableMapOf("offset" to offset.toString(), "limit" to "100")
            if (filter.isNotBlank()) params["status"] = filter
            client.get("$base/rows", params).obj()
        }) { result ->
            val total = result.getInt("total")
            val rows = result.getJSONArray("rows").objects()
            OptionPicker("表示", filter, listOf("" to "すべて") + statuses.toList()) { filter = it; offset = 0 }
            Row(horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                TextButton({ offset = maxOf(0, offset - 100) }, enabled = !action.busy && offset > 0) { Text("前へ") }
                TextButton({ offset += 100 }, enabled = !action.busy && total > offset + rows.size) { Text("次へ") }
                Button({
                    action.run {
                        preview = client.send("POST", "$base/register/preview",
                            JSONObject().put("selections", JSONArray(selected))).obj()
                    }
                }, enabled = chosen.size in 1..500 && !action.busy) { Text(chosen.size.toString() + " 件を確認") }
            }
            if (rows.isEmpty()) Notice("該当する明細はありません。")
            LazyColumn {
                items(rows, key = { it.getInt("line_no") }) { row ->
                    val number = row.getInt("line_no")
                    val label = statuses[row.label("status")] ?: "未確認"
                    val value = chosen[number]?.optJSONObject("row") ?: row.getJSONObject("proposal")
                    val selection = if (chosen.containsKey(number)) "選択済み　" else ""
                    ItemRow(entryTitle(value), value.label("description", "category", "account_alias"),
                        "$selection$number 行目　$label　" + value.label("occurred_on")) {
                        if (!action.busy) focused = row
                    }
                }
            }
        }
    }
}

private fun entryTitle(row: JSONObject): String {
    val amount = (row.opt("amount_minor") as? Number)?.toLong() ?: return "金額を確認してください"
    val unit = row.label("currency")
    val fractional = runCatching { java.util.Currency.getInstance(unit).defaultFractionDigits }.getOrDefault(0)
    val value = java.math.BigDecimal.valueOf(amount).movePointLeft(fractional.coerceAtLeast(0))
    val label = when (row.label("kind")) { "income" -> "入金"; "expense" -> "出金"; else -> "区分未確認" }
    return label + "　" + value.toPlainString() + " " + unit
}

@Composable
private fun ReviewLine(
    client: MobileClient, base: String, batch: String, item: JSONObject, selected: JSONObject?,
    close: () -> Unit, select: (JSONObject) -> Unit, reload: () -> Unit,
) {
    val number = item.getInt("line_no")
    val path = "$base/rows/$number"
    val state = rememberAction()
    val original = selected?.getJSONObject("row") ?: item.getJSONObject("proposal")
    val candidates = item.optJSONObject("match")?.rows("candidates").orEmpty()
    var confirm by remember { mutableStateOf<JSONObject?>(null) }
    var showSource by remember { mutableStateOf(false) }
    var excluding by remember { mutableStateOf(false) }
    var reason by remember { mutableStateOf("") }
    var date by remember { mutableStateOf(original.label("occurred_on")) }
    var kind by remember { mutableStateOf(original.label("kind")) }
    var amount by remember { mutableStateOf((original.opt("amount_minor") as? Number)?.toLong()?.toString().orEmpty()) }
    var currency by remember { mutableStateOf(original.stringOrNull("currency") ?: "JPY") }
    var account by remember { mutableStateOf(original.label("account_alias")) }
    var category by remember { mutableStateOf(original.label("category")) }
    var description by remember { mutableStateOf(original.label("description")) }
    var memo by remember { mutableStateOf(original.label("memo")) }
    var duplicate by remember { mutableStateOf(selected?.optBoolean("duplicate_confirmed") == true) }
    val required = item.label("status") in setOf("likely_duplicate", "possible_duplicate")
    val selectable = item.opt("selectable") == true &&
        item.label("status") !in setOf("registered", "already_registered", "excluded")
    val value = runCatching {
        selection(number, JSONObject().put("occurred_on", date).put("kind", kind)
            .put("amount_minor", amount.toLongOrNull()).put("currency", currency)
            .put("account_alias", account).put("category", category)
            .put("description", description).put("memo", memo), duplicate)
    }.getOrNull()
    val excludeKey = remember(number, reason) { operationKey() }
    fun back() {
        if (!state.busy) {
            if (confirm != null) confirm = null else close()
        }
    }
    BackHandler { back() }
    Sheet {
        ToolRow("$number 行目", "戻る", ::back)
        ActionStatus(state)
        val pending = confirm
        if (pending != null) {
            val link = pending.text("action")
            val preview = pending.getJSONObject("preview")
            val command = pending.getJSONObject("command")
            val title = if (link == "receipt-link") "レシートを紐付ける" else "紐付けを解除する"
            Heading(title)
            val target = preview.getJSONObject("row")
            ItemRow(entryTitle(target), target.label("description", "category"), target.label("occurred_on"))
            ItemRow("選択したレシート", pending.text("label"))
            Button({
                state.run {
                    val result = client.send("POST", "$path/$link", command).obj()
                    require(result.text("batch_ref") == batch && result.getInt("line_no") == number &&
                        result.stringOrNull("row_ref") != null)
                    reload()
                }
            }, enabled = !state.busy) { Text("確認して実行") }
            return@Sheet
        }
        ItemRow(entryTitle(original), original.label("description", "account_alias"), statuses[item.label("status")])
        TextButton({ showSource = !showSource }) { Text(if (showSource) "原文を閉じる" else "取込元の原文を表示") }
        if (showSource) Load(path, fetch = { client.get("$path/source").obj().text("text") }) { text ->
            SelectionContainer { Text(text) }
        }
        if (candidates.isNotEmpty()) Text("照合候補", style = MaterialTheme.typography.titleMedium)
        candidates.forEach { candidate ->
            val receipt = candidate.stringOrNull("receipt_candidate_ref")
            val title = candidate.label("description", "account_alias").ifBlank {
                when (candidate.label("kind")) { "receipt" -> "レシート"; "entry" -> "登録明細"; else -> "取込行" }
            }
            val detail = listOf(title, candidate.label("occurred_on"), entryTitle(candidate)).joinToString("　")
            ItemRow(title, entryTitle(candidate), candidate.label("occurred_on"))
            if (item.opt("status") == "registered" && candidate.opt("kind") == "receipt" && receipt != null) {
                Row {
                    listOf("receipt-link" to "紐付け", "receipt-unlink" to "解除").forEach { (op, label) ->
                        OutlinedButton({
                            state.run {
                                val request = JSONObject().put("receipt_candidate_ref", receipt)
                                val preview = client.send("POST", "$path/$op/preview", request).obj()
                                val command = receiptCommand(batch, number, receipt, preview, operationKey())
                                confirm = JSONObject().put("action", op).put("preview", preview)
                                    .put("command", command).put("label", detail)
                            }
                        }, enabled = !state.busy) { Text(label + "を確認") }
                    }
                }
            }
        }
        if (selectable) {
            TextFieldLine("日付　YYYY-MM-DD", date, { date = it })
            OptionPicker("区分", kind, listOf("income" to "入金", "expense" to "出金")) { kind = it }
            TextFieldLine("金額（最小通貨単位）", amount, { amount = it })
            TextFieldLine("通貨", currency, { currency = it.uppercase() })
            TextFieldLine("口座名", account, { account = it })
            TextFieldLine("分類", category, { category = it })
            TextFieldLine("説明", description, { description = it })
            TextFieldLine("メモ", memo, { memo = it })
            if (required) Row(verticalAlignment = Alignment.CenterVertically) {
                Checkbox(duplicate, { duplicate = it })
                Text("照合候補とは別の取引として登録")
            }
            Button({ select(requireNotNull(value)) },
                enabled = !state.busy && value != null && (!required || duplicate)) { Text("登録対象に選択") }
            TextButton({ excluding = !excluding }) { Text("登録から除外") }
            if (excluding) {
                TextFieldLine("除外理由", reason, { reason = it })
                Button({
                    state.run {
                        client.send("POST", "$path/exclude",
                            JSONObject().put("reason", reason.trim()).put("idempotency_key", excludeKey))
                        reload()
                    }
                }, enabled = !state.busy && reason.trim().length in 1..200) { Text("この行を除外する") }
            }
        }
    }
}
