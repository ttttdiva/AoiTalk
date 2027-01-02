package com.aoitalk.mobile.operations

import androidx.activity.compose.BackHandler
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.aoitalk.mobile.*
import com.aoitalk.mobile.chat.DeskModes
import com.aoitalk.mobile.chat.rememberDeskModes
import org.json.JSONArray
import org.json.JSONObject
import java.time.OffsetDateTime
import java.time.ZoneId
import java.time.format.DateTimeFormatter
import java.util.Locale

internal const val RULES = "/api/model-priorities"

private val priorityZone = ZoneId.of("Asia/Tokyo")
private val priorityTime = DateTimeFormatter.ofPattern("M/d(E) HH:mm", Locale.JAPAN).withZone(priorityZone)

/** The editor accepts Japanese wall time, even when the device is in another zone. */
internal fun JSONObject.priorityDeadline(reset: Boolean = optBoolean("until_reset")): String {
    val label = stringOrNull("deadline_label")
    val instant = timerInstant(stringOrNull("expires_at"), priorityZone)
        ?: return label ?: if (reset) "次の枠更新まで" else "期限未設定"
    val time = priorityTime.format(instant) + " 日本時間"
    if (!reset) return "$time まで"
    return (label?.substringBefore("（") ?: "次の枠更新まで") + "（$time）"
}

internal fun fundingClassSummary(model: JSONObject): String {
    val cls = model.stringOrNull("funding_class") ?: model.stringOrNull("cost_tier")
    val base = when (cls) {
        "granted_credit" -> "月次配布クレジット"
        "promo_credit" -> "付与枠"
        "free_daily" -> "日次無料枠"
        "free_first", "free_fallback" -> "無料"
        "subscription" -> "契約内"
        "local_gpu" -> "ローカル"
        "unlimited" -> "無制限"
        "prepaid", "purchased_credit" -> "購入残高"
        "paid", "metered" -> "従量課金"
        else -> return cls.orEmpty()
    }
    val status = model.optJSONObject("credit_allowance_status")
    return if (status != null) {
        val state = if (status.optBoolean("open", false)) "利用可能" else "停止中"
        "$base（$state）"
    } else {
        base
    }
}

internal fun creditAllowanceSummary(item: JSONObject): Pair<String, String> {
    val open = item.optBoolean("open", false)
    val state = if (open) "利用可能" else "停止中"
    val offset = item.stringOrNull("safety_offset_usd") ?: "-1.2"
    val cap = item.stringOrNull("effective_cap_usd")?.let { "$it USD" } ?: "未確認"
    val limit = item.stringOrNull("limit_usd")?.let { "$it USD" } ?: "0 USD"
    val parts = mutableListOf("枠区分: 月次配布クレジット", "安全補正 $offset USD", "実効上限 $cap")
    item.stringOrNull("period_used_usd")?.let { parts += "当期消費 $it USD" }
    item.optJSONObject("ledger")?.stringOrNull("reserved_usd")?.let { parts += "予約 $it USD" }
    parts += "残額 $limit"
    item.optJSONObject("plan")?.stringOrNull("next_renewal_on")?.let { parts += "次回更新予定 $it" }
    item.optJSONObject("external_limit")?.stringOrNull("enforce_limit_usd")?.let {
        parts += "外部 Enforce Limit $it USD（読取表示のみ）"
    }
    if (!open) {
        val reason = item.stringOrNull("reason_label") ?: item.stringOrNull("reason")
        if (!reason.isNullOrBlank()) parts += "停止理由: $reason"
    }
    return parts.joinToString("  ·  ") to state
}

internal suspend fun saveModelSettings(client: MobileClient, name: String, value: JSONObject) {
    if (client.role != "admin" || verifiedAccount(client).required("role") != "admin") throw RequestError(403)
    val request = JSONObject().put("key", "agent_jobs." + name).put("persist", true).put("value", value)
    if (!client.send("PATCH", "/api/settings", request).obj().flag("success")) throw ProtocolError()
}

internal fun quotaDetail(quota: JSONObject?): String = buildList {
    val ratio = (quota?.opt("used_ratio") as? Number)?.toDouble()
    add(ratio?.let { "使用率 ${(it * 100).toInt()}%" } ?: "使用率未確認")
    quota?.stringOrNull("resets_at")?.let { add("更新予定 " + stamp(it)) }
    quota?.stringOrNull("observed_at")?.let { add("最終確認 " + stamp(it)) }
    quota?.stringOrNull("next_check_at")?.let { add("次回確認 " + stamp(it)) }
    quota?.rows("windows")?.forEach { window ->
        val used = (window.opt("used_ratio") as? Number)?.toDouble()
        val name = (window.opt("minutes") as? Number)?.let { "${it}分枠" } ?: window.label("key")
        val usage = used?.let { "${(it * 100).toInt()}%" } ?: "使用率未確認"
        val carry = if (window.optBoolean("rolls_over")) "  繰越あり" else ""
        add("$name  $usage  更新 " + stamp(window.stringOrNull("resets_at")) + carry)
    }
}.joinToString("\n")

internal fun modelSwitch(disabled: List<String>, id: String) = JSONObject()
    .put("expected_disabled_models", JSONArray(disabled))
    .put("disabled_models", JSONArray(if (id in disabled) disabled - id else disabled + id))

internal fun providerState(provider: JSONObject?): String {
    val quota = provider?.optJSONObject("quota")
    val now = java.time.Instant.now()
    fun pending(key: String) = timerInstant(quota?.stringOrNull(key))?.isAfter(now) == true
    return when {
        pending("exhausted_until") || (quota?.optDouble("used_ratio") ?: 0.0) >= 1 && pending("resets_at") -> "枠切れ"
        quota?.optBoolean("recovery_pending") == true -> "クールタイム"
        else -> provider?.stringOrNull("status_label") ?: "未確認"
    }
}

private data class ModelData(val team: JSONObject?, val priorities: JSONObject, val admin: Boolean) {
    val rules = priorities.getJSONArray("rules").objects()
    val catalog = team?.optJSONObject("model_catalog")
    val ledger = team?.rows("model_ledger").orEmpty()
    val batchLedger = priorities.optionalRows("ledger")
    val routes = ledger.groupBy { it.label("model_id") }
    val providers = team?.rows("providers").orEmpty().associateBy { it.required("id") }
    val states by lazy {
        val labels = mapOf("server_error" to "サーバーエラー", "cooldown" to "クールタイム",
            "quota_exhausted" to "枠切れ", "provider_authentication_required" to "未ログイン",
            "free_cloud_key_not_configured" to "キーなし", "metered_billing_disabled" to "課金未許可", "balance_unknown" to "残高を確認できない",
            "api_billing_policy" to "課金条件外", "gemini_free_unavailable" to "無料枠を利用不可")
        team?.optJSONObject("auto_routes")?.let { roles ->
            roles.keys().asSequence().flatMap { roles.optJSONObject(it)?.rows("standard").orEmpty() }
                .mapNotNull { row -> labels[row.label("exclusion")]?.let { row.label("ledger_id") to it } }.toMap()
        }.orEmpty()
    }
}

@Composable
internal fun ModelPolicy(client: MobileClient, close: () -> Unit, initialTab: String = "優先設定", desk: DeskModes? = null) {
    val online by client.online.collectAsStateWithLifecycle()
    val action = rememberAction(client)
    var tab by remember { mutableStateOf(initialTab) }
    var replacing by remember { mutableStateOf<JSONObject?>(null) }
    var selected by remember { mutableStateOf<String?>(null) }
    var newRule by remember { mutableStateOf(false) }
    var deleting by remember { mutableStateOf<JSONObject?>(null) }
    var search by remember { mutableStateOf("") }
    var batch by remember(client) { mutableStateOf<Pair<String, ModelData>?>(null) }
    batch?.let { (mode, data) ->
        PriorityBatch(client, mode, data.batchLedger, data.rules, online, { batch = null }) {
            batch = null
            action.refresh(it)
        }
        return
    }
    fun up() {
        if (selected != null || newRule) { selected = null; newRule = false; replacing = null } else close()
    }
    BackHandler { if (!action.busy) up() }
    Column(Modifier.fillMaxSize()) {
        PageTitle("AI モデル", { if (!action.busy) up() }) { if (!action.busy) action.refresh() }
        ActionStatus(action)
        if (!online) Notice("この設定にはオンラインでの確認が必要です。")
        Load(client, online, action.revision, fetch = {
            val admin = client.role == "admin" && verifiedAccount(client).required("role") == "admin"
            val settings = client.get("/api/settings", mapOf("section" to "models")).obj().getJSONObject("settings")
            ModelData(settings.optJSONObject("job_team"), client.get(RULES).obj(), admin)
        }) { data ->
            if (newRule) {
                val route = data.ledger.find { it.opt("id") == selected }
                if (route == null) Notice("この経路は現在の台帳にありません。")
                else PriorityForm(client, data, route, replacing) {
                    up()
                    tab = "優先設定"
                    action.refresh("優先設定を保存しました。")
                }
                return@Load
            }
            val catalog = data.catalog
            val id = selected
            if (id != null) {
                if (catalog == null || !catalog.has(id)) Notice("このモデルは現在の台帳にありません。")
                else CatalogEditor(client, catalog, id, data.routes[id].orEmpty(), data.admin,
                    { selected = it; newRule = true }) { action.refresh("モデルを保存しました。") }
                return@Load
            }
            Choices {
                val switches = if (data.admin) listOf("利用モデル", "プロバイダー") else emptyList()
                (switches + listOf("優先設定", "モデル評価", "選出ルール", "候補一覧", "利用枠")).forEach {
                    FilterChip(tab == it, { tab = it }, { Text(it) })
                }
            }
            when (tab) {
                "利用モデル", "プロバイダー" -> {
                    val modes = desk ?: rememberDeskModes(client, online, true)
                    val plane = modes.snapshot
                    val team = data.team
                    if (modes.error != null) Notice(modes.error)
                    else if (plane != null && team != null && plane.has("paused_harnesses")) {
                        val paused = plane.strings("paused_harnesses")
                        val disabled = team.strings("disabled_models")
                        val editable = online && data.admin && plane.optBoolean("can_update") && !action.busy && !modes.saving
                        fun name(id: String) = data.providers[id]?.stringOrNull("label") ?: id
                        LazyColumn(Modifier.fillMaxSize()) {
                            if (tab == "プロバイダー") items(plane.strings("pausable_harnesses"), key = { it }) { executor ->
                                ToggleLine(name(executor), executor !in paused, editable) { on ->
                                    modes.update(plane, "paused_harnesses", JSONArray(if (on) paused - executor else paused + executor)) { action.refresh() }
                                }
                                Text(providerState(data.providers[executor]), style = MaterialTheme.typography.bodyMedium)
                                HorizontalDivider()
                            } else items(data.routes.keys.toList(), key = { it }) { model ->
                                val title = catalog?.optJSONObject(model)?.stringOrNull("label") ?: model
                                ToggleLine(title, model !in disabled, editable && team.has("disabled_models")) {
                                    action.run {
                                        saveModelSettings(client, "team", modelSwitch(disabled, model))
                                        action.refresh()
                                    }
                                }
                                val routes = data.routes.getValue(model)
                                routes.forEach { row ->
                                    val id = row.required("executor")
                                    val label = if (routes.count { it.opt("executor") == id } > 1) row.label("label") else name(id)
                                    val credit = row.optJSONObject("credit_allowance_status")
                                    val state = if (id in paused) "経路が無効" else row.stringOrNull("status_label") ?: when {
                                        credit?.opt("open") == false -> credit.stringOrNull("reason_label") ?: "クレジット停止中"
                                        else -> data.states[row.required("id")] ?: providerState(data.providers[id])
                                    }
                                    Text("$label  ·  $state", style = MaterialTheme.typography.bodyMedium)
                                }
                                HorizontalDivider()
                            }
                        }
                    }
                }
                "優先設定" -> LazyColumn(Modifier.fillMaxSize()) {
                    item {
                        Choices {
                            Button({ batch = "set" to data }, enabled = online && !action.busy && data.batchLedger.isNotEmpty()) {
                                Text("一時優先を一括設定")
                            }
                            if (data.ledger.isNotEmpty()) OutlinedButton({ tab = "モデル評価" }, enabled = online && !action.busy) {
                                Text("モデルを選んで優先設定を追加")
                            }
                            if (data.rules.isNotEmpty()) {
                                TextButton({ batch = "edit" to data }, enabled = online && !action.busy) { Text("一括編集") }
                                TextButton({ batch = "clear" to data }, enabled = online && !action.busy) { Text("一括解除") }
                            }
                        }
                        if (data.rules.isEmpty()) Notice("有効な期間限定の設定はありません。")
                    }
                    items(data.rules, key = { it.required("id") }) { rule ->
                        val route = data.ledger.find { it.label("id") == rule.label("ledger_id") }
                        Section(rule.label("ledger_label").modelLabel(route?.modelDisabled == true))
                        val mode = if (rule.label("direction") == "avoid") "使用を避ける" else "優先"
                        val rank = if (rule.isNull("rank")) "" else "  ·  " + rule.optInt("rank") + "位"
                        Text(rule.label("use_label", "use") + "  ·  " + mode + rank)
                        Text(rule.priorityDeadline())
                        rule.stringOrNull("reason")?.let { Text(it) }
                        Choices {
                            if (route != null) {
                                TextButton({
                                    selected = rule.required("ledger_id")
                                    replacing = rule
                                    newRule = true
                                }, enabled = online && !action.busy) { Text("編集") }
                            }
                            val ordered = data.rules.filter {
                                it.opt("use") == rule.opt("use") && it.opt("direction") == "prefer" && !it.isNull("rank")
                            }.sortedBy { it.optInt("rank") }
                            val previous = ordered.indexOf(rule)
                            if (previous >= 0) for (n in listOf(-1,1)) {
                                TextButton({
                                    val reordered = ordered.toMutableList().apply { add(previous+n,removeAt(previous)) }
                                    action.run {
                                        verifiedAccount(client)
                                        val changed = client.send("POST", RULES, priorityOrder(reordered)).rows("rules")
                                        if (changed.size != ordered.size ||
                                            changed.any { row -> reordered.getOrNull(row.optInt("rank")-1)?.opt("ledger_id") != row.opt("ledger_id") }) {
                                            throw ProtocolError()
                                        }
                                        action.refresh("順位を更新しました。")
                                    }
                                }, enabled = online && !action.busy && ordered.size <= 200 && previous+n in ordered.indices) {
                                    Text(if (n < 0) "上へ" else "下へ")
                                }
                            }
                            TextButton({ deleting = rule }, enabled = online && !action.busy) { Text("解除") }
                        }
                        HorizontalDivider()
                    }
                }
                "モデル評価" -> {
                    if (catalog == null) Notice(if (data.admin) "モデル台帳を取得できません。" else "台帳の閲覧には管理者権限が必要です。")
                    else {
                        TextFieldLine("名前・経路を検索", search, { search = it })
                        CatalogList(catalog, data.routes, data.team?.optJSONObject("model_selection"), search) { selected = it }
                    }
                }
                "選出ルール" -> {
                    val policy = data.team?.optJSONObject("model_selection")
                    if (policy == null || catalog == null) Notice(if (data.admin) "選出ルールを取得できません。" else "選出ルールの閲覧には管理者権限が必要です。")
                    else SelectionEditor(client, policy, catalog, data.ledger, data.admin) { action.refresh("選出ルールを保存しました。") }
                }
                "候補一覧" -> if (data.team == null) Notice("候補の閲覧には管理者権限が必要です。")
                    else SelectionPreview(data.team, data.ledger)
                else -> LazyColumn(Modifier.fillMaxSize()) {
                    val allowances = data.team?.optJSONObject("credit_allowance")
                    val allowanceEntries = allowances?.keys()?.asSequence()?.sorted()?.mapNotNull { key ->
                        allowances.optJSONObject(key)?.let { key to it }
                    }?.toList().orEmpty()
                    items(allowanceEntries) { (providerKey, item) ->
                        val (detail, state) = creditAllowanceSummary(item)
                        val title = when (providerKey) {
                            "openai" -> "OpenAI 月次配布クレジット"
                            "anthropic" -> "Claude 月次配布クレジット"
                            "vercel" -> "Vercel 月次配布クレジット"
                            else -> "$providerKey 月次配布クレジット"
                        }
                        Column(Modifier.fillMaxWidth().padding(vertical = 10.dp),
                            verticalArrangement = Arrangement.spacedBy(3.dp)) {
                            Text(state, style = MaterialTheme.typography.labelMedium, color = MaterialTheme.colorScheme.primary)
                            Text(title, style = MaterialTheme.typography.titleMedium)
                            Text(detail, style = MaterialTheme.typography.bodyMedium, color = MaterialTheme.colorScheme.onSurfaceVariant)
                        }
                        HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
                    }
                    val rows = data.team?.rows("providers").orEmpty()
                    if (rows.isEmpty() && allowanceEntries.isEmpty()) item { Notice("確認できる利用枠がありません。") }
                    items(rows) { provider ->
                        val quota = provider.optJSONObject("quota")
                        val state = providerState(provider)
                        Column(Modifier.fillMaxWidth().padding(vertical = 10.dp)) {
                            Text(state, style = MaterialTheme.typography.labelMedium, color = MaterialTheme.colorScheme.primary)
                            Text(provider.label("label", "id"), style = MaterialTheme.typography.titleMedium)
                            Text(quotaDetail(quota), style = MaterialTheme.typography.bodyMedium)
                        }
                        HorizontalDivider()
                    }
                }
            }
        }
    }
    deleting?.let { rule ->
        Confirm("優先設定を解除", rule.label("ledger_label") + "  ·  " + rule.label("use_label"),
            "解除", { deleting = null }) {
            action.run {
                verifiedAccount(client)
                val result = client.send("DELETE", RULES + "/" + segment(rule.required("id"))).obj()
                if (!result.flag("deleted")) throw ProtocolError()
                action.refresh("設定を解除しました。")
            }
        }
    }
}

internal fun priorityOrder(ordered: List<JSONObject>): JSONObject {
    require(ordered.isNotEmpty() && ordered.size <= 200)
    val use = ordered.first().required("use")
    require(ordered.map { it.required("ledger_id") }.distinct().size == ordered.size)
    val patch = JSONArray()
    ordered.forEachIndexed { index,row ->
        require(row.required("use") == use && row.required("direction") == "prefer")
        patch.put(JSONObject().put("ledger_id",row.required("ledger_id")).put("use",use).put("direction","prefer")
            .put("rank",index+1).put("replace_rule_id",row.required("id")).put("order_only",true))
    }
    return JSONObject().put("rules",patch)
}

internal fun deadline(period: String, custom: String, now: OffsetDateTime): String? {
    val end = when (period) {
        "month" -> now.atZoneSameInstant(priorityZone).toLocalDate().plusMonths(1).withDayOfMonth(1).atStartOfDay(priorityZone).toInstant()
        "custom" -> timerInstant(custom, priorityZone) ?: return null
        else -> now.plusHours(period.toLongOrNull() ?: return null).toInstant()
    }
    return end.takeIf { it > now.toInstant() && it <= now.plusDays(31).toInstant() }?.toString()
}

internal val priorityUses = selectionRoles.filter { it.first != "desk" } + ("aux" to "補助")

internal fun priorityPeriods(canKeep: Boolean) = buildList {
    if (canKeep) add("keep" to "現在の期限を維持")
    addAll(listOf("1" to "1時間","6" to "6時間","24" to "24時間","72" to "3日間","168" to "7日間",
        "336" to "14日間","720" to "30日間","month" to "今月末まで","reset" to "次の枠更新まで","custom" to "日時を指定"))
}

@Composable
private fun PriorityForm(client: MobileClient, data: ModelData, original: JSONObject, previous: JSONObject?, finished: () -> Unit) {
    val action = rememberAction(client, original)
    var ledger by remember { mutableStateOf(original.required("id")) }
    val model = data.ledger.firstOrNull { it.label("id") == ledger } ?: return
    val targets = priorityUses
    var use by remember { mutableStateOf(previous?.required("use") ?: "worker") }
    var prefer by remember { mutableStateOf(previous?.opt("direction") != "avoid") }
    var expiry by remember { mutableStateOf(if (previous != null) "keep" else "24") }
    var custom by remember { mutableStateOf("") }
    var effort by remember(ledger) { mutableStateOf(previous?.takeIf { it.opt("ledger_id") == ledger }?.label("effort").orEmpty()) }
    var reason by remember { mutableStateOf(previous?.label("reason").orEmpty()) }
    var rank by remember(use) { mutableStateOf(previous?.takeIf { it.opt("use") == use && !it.isNull("rank") }?.optInt("rank")?.toString().orEmpty()) }
    Sheet {
        OptionPicker("経路", ledger, data.ledger.filter {
            it.opt("id") == ledger || !it.modelDisabled && it.opt("model_id") != "gpt-dots"
        }.map { it.required("id") to it.label("label").modelLabel(it.modelDisabled) }) { ledger = it }
        OptionPicker("選出する用途", use, targets) { use = it }
        Choices {
            FilterChip(prefer, { prefer = true }, { Text("優先") })
            FilterChip(!prefer, { prefer = false }, { Text("使用を避ける") })
        }
        if (prefer) {
            TextFieldLine("順位（任意）", rank, { rank = it })
            val options = model.strings("priority_effort_options")
            if (options.isNotEmpty()) OptionPicker("推論量", effort, listOf("" to "既定") + options.map { it to it }) { effort = it }
        }
        OptionPicker("期間", expiry, priorityPeriods(previous != null)) { expiry = it }
        if (expiry == "keep" && previous != null) Text(previous.priorityDeadline())
        if (expiry == "custom") TextFieldLine("終了日時（日本時間またはタイムゾーン付き）", custom, { custom = it })
        TextFieldLine("理由（任意）", reason, { reason = it }, lines = 2)
        ActionStatus(action)
        val validRank = !prefer || rank.isBlank() || (rank.toIntOrNull() ?: 0) in 1..10000
        val validTime = when (expiry) {
            "keep" -> previous?.stringOrNull("expires_at") != null
            "reset" -> true
            else -> deadline(expiry,custom,OffsetDateTime.now()) != null
        }
        if (!validRank || !validTime) Notice("順位は1〜10000、終了日時は31日以内の未来を指定してください。")
        Button({
            val expires = when (expiry) {
                "keep" -> previous?.stringOrNull("expires_at")
                "reset" -> null
                else -> deadline(expiry,custom,OffsetDateTime.now()) ?: return@Button
            }
            val reset = expiry == "reset"
            val rule = JSONObject().put("ledger_id",ledger).put("use",use)
                .put("direction",if (prefer) "prefer" else "avoid").put("reason",reason.trim())
                .put("until_reset",reset).put("expires_at",expires ?: JSONObject.NULL)
            if (prefer && rank.isNotBlank()) rule.put("rank",rank.toInt())
            if (prefer && effort.isNotBlank()) rule.put("effort",effort)
            if (previous != null) rule.put("replace_rule_id",previous.required("id"))
            val rules = JSONArray().put(rule)
            action.run {
                verifiedAccount(client)
                val saved = client.send("POST",RULES,JSONObject().put("rules",rules)).rows("rules")
                if (saved.none { it.opt("ledger_id") == ledger && it.opt("use") == use && !it.isNull("expires_at") }) throw ProtocolError()
                finished()
            }
        }, enabled = !action.busy && validRank && validTime && reason.length <= 500 && targets.any { it.first == use } && model.opt("model_id") != "gpt-dots" && !model.modelDisabled) {
            Text(if (previous != null) "優先設定を保存" else "設定を追加")
        }
    }
}
