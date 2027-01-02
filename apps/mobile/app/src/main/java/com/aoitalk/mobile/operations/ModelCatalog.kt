package com.aoitalk.mobile.operations

import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import com.aoitalk.mobile.*
import java.net.URI
import java.time.LocalDate
import org.json.JSONObject

private fun JSONObject.numberText(key: String) = (opt(key) as? Number)?.toString().orEmpty()

internal fun JSONObject.performanceLabel() = numberText("score").takeIf { it.isNotEmpty() }?.let { "$it 点" } ?: "未採点"

internal data class CatalogDraft(
    val score: String,
    val input: String,
    val output: String,
    val url: String,
    val date: String,
) {
    val valid get() = (score.isBlank() || (score.toIntOrNull() ?: -1) in 0..100) &&
        listOf(input, output).all { raw ->
            raw.isBlank() || raw.toDoubleOrNull()?.let { it.isFinite() && it >= 0 } == true
        } && (url.isBlank() || (url.length <= 2048 && runCatching {
            val uri = URI(url)
            uri.scheme in listOf("http", "https") && uri.host != null && uri.userInfo == null
        }.getOrDefault(false))) && (date.isBlank() || runCatching { LocalDate.parse(date).toString() == date }.getOrDefault(false))
}

internal fun catalogDraft(row: JSONObject) = CatalogDraft(
    row.numberText("score"), row.numberText("input_usd_per_1m"), row.numberText("output_usd_per_1m"),
    row.label("pricing_url"), row.label("price_checked_at"),
)

internal fun catalogRequest(original: JSONObject, id: String, draft: CatalogDraft): JSONObject {
    require(draft.valid && original.has(id))
    val changed = JSONObject(original.toString())
    changed.getJSONObject(id)
        .put("score", draft.score.toIntOrNull() ?: JSONObject.NULL)
        .put("input_usd_per_1m", draft.input.toDoubleOrNull() ?: JSONObject.NULL)
        .put("output_usd_per_1m", draft.output.toDoubleOrNull() ?: JSONObject.NULL)
        .put("pricing_url", draft.url.trim()).put("price_checked_at", draft.date.trim())
    return JSONObject().put("expected", original).put("settings", changed)
}

internal fun bannedEverywhere(policy: JSONObject, id: String): Boolean {
    val roles = policy.optJSONObject("roles") ?: return false
    return roles.length() > 0 && roles.keys().asSequence().all { id in roles.getJSONObject(it).strings("banned") }
}

@Composable
internal fun CatalogList(
    catalog: JSONObject, routes: Map<String, List<JSONObject>>, policy: JSONObject?, search: String, select: (String) -> Unit,
) {
    val shown = remember(catalog, search) {
        catalog.keys().asSequence().filter { id ->
            id.contains(search, true) || catalog.getJSONObject(id).label("label").contains(search, true) ||
                routes[id].orEmpty().any { route ->
                    listOf("id", "label", "executor").any { route.label(it).contains(search, true) }
                }
        }.sortedByDescending { catalog.getJSONObject(it).optInt("score", -1) }.toList()
    }
    LazyColumn(Modifier.fillMaxSize()) {
        if (shown.isEmpty()) item { Notice(if (search.isBlank()) "登録モデルがありません。" else "一致するモデルがありません。") }
        items(shown, key = { it }) { id ->
            val row = catalog.getJSONObject(id)
            val values = buildList {
                add(row.performanceLabel())
                add("${routes[id].orEmpty().size}経路")
                if (policy != null && bannedEverywhere(policy, id)) add("全役割で禁止")
            }
            ItemRow(row.stringOrNull("label") ?: id, values.joinToString("  ")) { select(id) }
        }
    }
}

@Composable
internal fun CatalogEditor(
    client: MobileClient, catalog: JSONObject, id: String, routes: List<JSONObject>, admin: Boolean,
    priority: (String) -> Unit, saved: () -> Unit,
) {
    val action = rememberAction(client, catalog)
    val model = catalog.getJSONObject(id)
    var history by remember(model) { mutableStateOf<JSONObject?>(null) }
    history?.let { Benchmarks(client, it) { history = null }; return }
    val initial = remember(model) { catalogDraft(model) }
    var draft by remember(model) { mutableStateOf(initial) }
    val editable = admin && !action.busy
    Sheet {
        Section(model.stringOrNull("label") ?: id)
        TextFieldLine("性能点（0〜100）", draft.score, { draft = draft.copy(score = it) }, enabled = editable)
        Text("標準API単価（100万トークンあたりのUSD）")
        TextFieldLine("入力単価", draft.input, { draft = draft.copy(input = it) }, enabled = editable)
        TextFieldLine("出力単価", draft.output, { draft = draft.copy(output = it) }, enabled = editable)
        TextFieldLine("料金表URL", draft.url, { draft = draft.copy(url = it) }, enabled = editable)
        TextFieldLine("確認日（YYYY-MM-DD）", draft.date, { draft = draft.copy(date = it) }, enabled = editable)
        if (!draft.valid) Notice("点数・単価・URL・確認日の形式を確認してください。単価は0以上です。")
        ActionStatus(action)
        if (admin) Choices {
            Button({
                val request = catalogRequest(catalog, id, draft)
                action.run { saveModelSettings(client, "model_catalog", request); saved() }
            }, enabled = editable && draft.valid && draft != initial) { Text("モデルを保存") }
            TextButton({ draft = initial }, enabled = editable && draft != initial) { Text("変更を取り消す") }
        }
        listOf("score_source", "score_note", "price_source", "price_note").mapNotNull { model.stringOrNull(it) }
            .forEach { Text(it, style = MaterialTheme.typography.bodyMedium) }
        Section("実行経路")
        routes.forEach { route ->
            Text(route.label("label", "id"), style = MaterialTheme.typography.titleSmall)
            Text(listOfNotNull(route.stringOrNull("executor"), fundingClassSummary(route),
                route.optJSONObject("route")?.stringOrNull("effort"),
                MODEL_DISABLED.takeIf { route.modelDisabled }).joinToString("  "))
            val pools = route.strings("allowance_ids")
            if (pools.isNotEmpty()) Text("利用枠　" + pools.joinToString(" / "), style = MaterialTheme.typography.bodyMedium)
            Choices {
                if (id != "gpt-dots" && !route.modelDisabled) OutlinedButton(
                    { priority(route.required("id")) }, enabled = !action.busy && draft == initial,
                ) { Text("期間限定の優先設定") }
                if (admin) TextButton({ history = route }, enabled = !action.busy) { Text("評価履歴") }
            }
            HorizontalDivider()
        }
    }
}

internal fun candidateStatus(row: JSONObject): String = when (val code = row.stringOrNull("exclusion")) {
    "role_banned" -> "役割で禁止"
    "model_disabled" -> "モデルが無効"
    "harness_paused" -> "経路が無効"
    "quota_exhausted" -> "枠切れ"
    "effort_unavailable" -> "推論強度を利用不可"
    "route_unconfigured" -> "経路未設定"
    "duplicate_effort" -> "同じ推論強度"
    "provider_authentication_required" -> "再認証が必要"
    "concurrency_limit" -> "同時実行上限"
    "api_billing_policy", "metered_billing_disabled" -> "課金設定で対象外"
    "image_unsupported" -> "画像入力非対応"
    "tools_unsupported" -> "ツール非対応"
    "harness_unavailable", "server_error" -> "サーバーエラー"
    "cooldown" -> "クールタイム"
    "free_cloud_model_not_allowed" -> "無料枠の対象外"
    "free_cloud_disabled_by_owner" -> "経路が無効"
    "free_cloud_key_not_configured" -> "APIキー未設定"
    "free_cloud_account_id_not_configured" -> "アカウント未設定"
    "free_cloud_free_plan_disabled" -> "無料プラン未確認"
    "free_cloud_connection_not_verified" -> "接続未確認"
    "gemini_free_unavailable" -> "無料枠を利用不可"
    "balance_unknown" -> "残高を確認できない"
    "campaign_unavailable" -> "付与枠を利用不可"
    "sakana_workspace_or_not_ready" -> "作業環境または接続が未対応"
    "gemini_web_not_ready", "claude_duet_not_ready", "sakana_code_not_ready" -> "準備未完了"
    "excluded_ledger_id" -> "除外した経路"
    null -> when {
        row.optBoolean("alternative") -> "同枠の代替"
        row.opt("selection_reason") == "last" -> "最終予備"
        row.opt("selection_reason") == "desk_free" -> "無料の予備"
        row.opt("route_stage") == "reserve" -> "予備"
        row.opt("selection_reason") == "temporary" -> "期間限定"
        row.opt("selection_reason") == "easy_free" -> "軽い作業の無料優先"
        row.opt("selection_reason") == "sparing" -> "軽いモデルを優先"
        row.opt("selection_reason") == "explicit" -> "明示順位"
        row.opt("selection_reason") == "automatic" -> "自動（性能点順）"
        else -> "通常"
    }
    else -> if (code.endsWith("_not_ready")) "準備未完了" else "利用不可"
}

@Composable
internal fun SelectionPreview(team: JSONObject, ledger: List<JSONObject>) {
    var role by remember { mutableStateOf("desk") }
    var level by remember { mutableStateOf("standard") }
    val routes = remember(ledger) { ledger.associateBy { it.required("id") } }
    val rows = remember(team, role, level) {
        var rank = 0
        team.optJSONObject("auto_routes")?.optJSONObject(role)?.optionalRows(level)?.map { row ->
            val numbered = row.isNull("exclusion") && !row.optBoolean("alternative")
            val prefix = if (numbered) "${++rank}位　" else ""
            row to (prefix + candidateStatus(row))
        }
    }
    LazyColumn(Modifier.fillMaxSize()) {
        item {
            Choices {
                OptionPicker("選出する用途", role, selectionRoles) { role = it }
                OptionPicker("難易度", level, listOf("light" to "軽い", "standard" to "標準", "hard" to "高難度")) { level = it }
            }
            if (rows == null) Notice("候補を取得できません。")
            else if (rows.isEmpty()) Notice("候補がありません。")
        }
        items(rows.orEmpty()) { (row, status) ->
            val route = routes[row.opt("ledger_id")]
            val detail = listOfNotNull(row.performanceLabel(), row.stringOrNull("effort"),
                route?.let(::fundingClassSummary)).joinToString("  ")
            val title = route?.label("label", "id") ?: row.label("model_id", "ledger_id")
            ItemRow(title, detail, status)
        }
    }
}
