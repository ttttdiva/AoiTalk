package com.aoitalk.mobile.operations

import com.aoitalk.mobile.Reveal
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

private val verdicts = mapOf(
    "prepared" to "準備済み・未計測", "measured" to "計測済み", "excluded" to "採点対象外",
    "not_comparable" to "比較対象外", "insufficient_anchors" to "比較用の実測が不足しています",
    "anchor_conflict" to "台帳と実測の順位が不一致", "anchor_no_resolution" to "評価の識別力が不足しています",
    "outside_anchor_range" to "比較範囲外", "advisory" to "採用候補（手動確認）",
    "route_mismatch" to "指定した経路と実行した経路が異なります", "tool_activity" to "外部ツールを使用",
    "operational_failure" to "経路・利用枠などの失敗", "unverified_source" to "手動取込・未照合",
)

internal fun measurement(usage: JSONObject?, prefix: String): String {
    if (usage == null) return "未計測"
    val amount = usage.opt(prefix + "_tokens") as? Number ?: return "未計測"
    return if (usage.opt(prefix + "_known") == true) amount.toString() else amount.toString() + "以上（未確定）"
}

private fun scoreLine(row: JSONObject): String {
    val score = (row.opt("raw_score") as? Number)?.let { it.toString() + "%" } ?: "未計測"
    val baseline = (row.opt("baseline") as? Number)?.let { it.toString() + "点" } ?: "未設定"
    return "正答率 " + score + "  ·  台帳 " + baseline
}

/** Read evidence only when opened. The benchmark result never edits a score. */
@Composable
internal fun Benchmarks(client: MobileClient, model: JSONObject, back: () -> Unit) {
    val ident = model.required("id")
    var step by remember(client, ident) { mutableIntStateOf(0) }
    var detail by remember(client, ident) { mutableStateOf<String?>(null) }
    fun up() { if (detail == null) back() else detail = null }
    BackHandler { up() }
    Column(Modifier.fillMaxSize()) {
        PageTitle("ベンチマーク履歴", ::up)
        Load(client, ident, step, detail, fetch = {
            val query = mutableMapOf("offset" to step.toString(), "limit" to "20")
            detail?.let { query["run_id"] = it }
            val result = client.get("/api/model-benchmarks/" + segment(ident), query).obj()
            if (result.required("ledger_id") != ident || result.getInt("offset") != step) throw ProtocolError()
            val rows = result.getJSONArray("runs").objects()
            if (rows.any { it.required("ledger_id") != ident || it.required("id").isBlank() }) throw ProtocolError()
            val requested = if (detail == null) null else result.getJSONObject("detail")
            if (requested != null && (requested.required("id") != detail || requested.required("ledger_id") != ident))
                throw ProtocolError()
            Triple(rows, result.flag("has_more"), requested)
        }) { (rows, more, selected) ->
            if (selected == null) {
                LazyColumn(Modifier.fillMaxSize()) {
                    item {
                        Section(model.label("label"))
                        if (rows.isEmpty()) Notice("ベンチマーク未計測")
                    }
                    items(rows) { row ->
                        val state = verdicts[row.label("status")] ?: row.label("status")
                        val imported = if (row.opt("source") == "imported") "  ·  未照合" else ""
                        ItemRow(scoreLine(row), stamp(row.stringOrNull("finished_at") ?: row.stringOrNull("created_at")),
                            row.label("use") + "  ·  " + state + imported) { detail = row.required("id") }
                    }
                    item {
                        Choices {
                            if (step > 0) TextButton({ step = (step - 20).coerceAtLeast(0) }) { Text("前の20件") }
                            if (more) TextButton({ step += 20 }) { Text("次の20件") }
                        }
                    }
                }
            } else key(selected) { BenchmarkReport(selected) }
        }
    }
}

@Composable
private fun BenchmarkReport(run: JSONObject) {
    var expanded by remember { mutableStateOf<String?>(null) }
    var receipts by remember { mutableStateOf(false) }
    val evidence = run.optJSONObject("evidence")
    val usage = evidence?.optJSONObject("usage")
    val route = run.optJSONObject("route")
    val calibration = run.optJSONObject("calibration")
    Sheet {
        Section(listOfNotNull(route?.stringOrNull("provider"), route?.stringOrNull("model"), route?.stringOrNull("effort")).joinToString(" / "))
        Text(scoreLine(run))
        Text(run.label("description"))
        run.stringOrNull("reason")?.let { Notice(verdicts[it] ?: it) }
        calibration?.let {
            val result = it.label("state")
            Text((verdicts[result] ?: result) + "　比較基準 " + it.optInt("anchor_count") + "件")
            if (!it.isNull("score")) Text("採用候補　" + it.optInt("score") + "点")
        }
        Text("入力 " + measurement(usage, "input") + "  ·  出力 " + measurement(usage, "output") + " トークン")
        if (run.rows("peers").isNotEmpty()) {
            Section("同じ試験の比較")
            run.rows("peers").forEach { peer ->
                val peerRoute = peer.optJSONObject("route")
                ItemRow(peerRoute?.label("model").orEmpty(), scoreLine(peer),
                    if (peer.opt("anchor") == true) "比較基準" else "比較モデル")
            }
        }
        val result = run.optJSONObject("result")
        result?.stringOrNull("format_error")?.let { Notice(it) }
        val cases = result?.rows("cases").orEmpty()
        if (cases.isNotEmpty()) Section("課題別の採点根拠")
        cases.forEach { item ->
            val id = item.label("id")
            ItemRow(item.label("title"), status = if (item.opt("passed") == true) "合格" else "不合格") {
                expanded = if (expanded == id) null else id
            }
            Reveal(expanded == id, spacing = 8.dp) {
                SelectionContainer { Text(item.label("prompt") + "\n回答　" + display(item.opt("answer"))) }
                item.rows("checks").forEach { check ->
                    Text((if (check.opt("passed") == true) "合格　" else "不合格　") + check.label("label"))
                    check.stringOrNull("reason")?.let { Notice(it) }
                    SelectionContainer {
                        Text("期待　" + display(check.opt("expected")) + "\n実測　" + display(check.opt("actual")))
                    }
                }
            }
        }
        OutlinedButton({ receipts = !receipts }) { Text(if (receipts) "証跡を閉じる" else "入出力と証跡") }
        Reveal(receipts) {
            SelectionContainer {
                Text("評価 ID　" + run.label("id") + "\n試行 ID　" + (evidence?.stringOrNull("attempt_id") ?: "未照合") +
                    "\n問題集 SHA-256　" + run.label("suite_hash") +
                    "\n受領票 SHA-256　" + (run.stringOrNull("receipt_hash") ?: "未確認") +
                    "\n\n入力\n" + run.label("prompt") + "\n\n出力\n" + run.label("output"))
            }
        }
    }
}
