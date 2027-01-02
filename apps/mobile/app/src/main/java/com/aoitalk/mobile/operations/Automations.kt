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
import java.time.LocalTime
import java.time.OffsetDateTime
import java.time.ZoneId
import java.util.UUID

private const val AUTOMATIONS = "/api/automations"

private val frequency = listOf(
    "daily" to "毎日", "weekly" to "毎週", "monthly" to "毎月", "interval" to "一定間隔",
    "once" to "一度のみ", "cron" to "cron",
)
private val eventLabels = listOf(
    "chat.message" to "チャット受信", "card.started" to "チャット開始", "card.completed" to "チャット完了",
    "card.failed" to "チャット失敗", "task.changed" to "タスク変更", "project.changed" to "プロジェクト変更",
    "external.event" to "外部イベント",
)
private val eventFilters = mapOf(
    "chat.message" to listOf("conversation_id", "message_id"),
    "card.started" to listOf("card_id", "status"), "card.completed" to listOf("card_id", "status"),
    "card.failed" to listOf("card_id", "status"), "task.changed" to listOf("task_id", "activity_type"),
    "project.changed" to listOf("project_id", "change"), "external.event" to emptyList(),
)
private val dayNames = listOf("月", "火", "水", "木", "金", "土", "日")

internal data class TriggerFields(
    val kind: String = "schedule",
    val mode: String = "daily",
    val timezone: String = "Asia/Tokyo",
    val time: String = "09:00",
    val at: String = "",
    val minutes: String = "60",
    val weekdays: Set<Int> = emptySet(),
    val day: String = "1", val cron: String = "",
    val start: String = "", val end: String = "",
    val event: String = "chat.message", val filters: Map<String, String> = emptyMap(),
    val condition: String = "", val taskId: String = "",
) {
    fun request(): JSONObject {
        val data = JSONObject().put("kind", kind)
        when (kind) {
            "schedule" -> {
                fun clock(value: String): String {
                    require(value.length == 5)
                    LocalTime.parse(value)
                    return value
                }
                ZoneId.of(timezone)
                data.put("mode", mode).put("timezone", timezone)
                if (start.isNotBlank() || end.isNotBlank()) data.put("window_start", clock(start)).put("window_end", clock(end))
                when (mode) {
                    "once" -> data.put("at", OffsetDateTime.parse(at).toString())
                    "daily" -> data.put("time", clock(time))
                    "weekly" -> {
                        require(weekdays.isNotEmpty() && weekdays.all { it in 0..6 })
                        data.put("weekdays", JSONArray(weekdays.sorted())).put("time", clock(time))
                    }
                    "monthly" -> {
                        val n = day.toInt()
                        require(n == -1 || n in 1..31)
                        data.put("month_day", n).put("time", clock(time))
                    }
                    "interval" -> data.put("interval_minutes", minutes.toInt().also { require(it in 1..525600) })
                    "cron" -> data.put("cron", cron.trim().also { require(it.split(Regex("\\s+")).size == 5) })
                    else -> throw ProtocolError()
                }
            }
            "event" -> {
                val allowed = eventFilters[event] ?: throw ProtocolError()
                val selected = JSONObject()
                filters.forEach { (key, value) ->
                    require(key in allowed && value.length <= 200)
                    if (value.isNotBlank()) selected.put(key, value.trim())
                }
                data.put("event_type", event).put("filters", selected)
                if (condition.isNotBlank()) data.put("semantic_condition", condition.trim())
            }
            "task" -> if (taskId.isNotBlank()) data.put("task_id", UUID.fromString(taskId.trim()).toString())
            else -> throw ProtocolError()
        }
        return data
    }
}

private fun triggerFields(row: JSONObject?): TriggerFields {
    val data = row?.getJSONObject("trigger") ?: return TriggerFields()
    val days = data.optJSONArray("weekdays")
    val filters = data.optJSONObject("filters")
    return TriggerFields(
        data.required("kind"), data.stringOrNull("mode") ?: "daily",
        data.stringOrNull("timezone") ?: "Asia/Tokyo", data.stringOrNull("time") ?: "09:00", data.label("at"),
        data.optInt("interval_minutes", 60).toString(),
        days?.let { values -> List(values.length()) { values.getInt(it) }.toSet() }.orEmpty(),
        data.optInt("month_day", 1).toString(), data.label("cron"), data.label("window_start"), data.label("window_end"),
        data.stringOrNull("event_type") ?: "chat.message",
        filters?.keys()?.asSequence()?.associateWith { filters.text(it) }.orEmpty(),
        data.label("semantic_condition"), data.label("task_id"),
    )
}

/** Whole hours and days read as such; other intervals keep minutes. */
internal fun intervalLabel(minutes: String): String {
    val value = minutes.toIntOrNull()?.takeIf { it > 0 } ?: return "一定間隔"
    return when {
        value % 1440 == 0 -> "${value / 1440}日ごと"
        value % 60 == 0 -> "${value / 60}時間ごと"
        else -> "${value}分ごと"
    }
}

private fun windowed(t: TriggerFields) = t.start.isNotBlank() && t.end.isNotBlank()

/** The time zone is shown only when it differs from this device's zone. */
internal fun triggerLabel(row: JSONObject, zone: String = ZoneId.systemDefault().id): String {
    val t = triggerFields(row)
    return when (t.kind) {
        "event" -> eventLabels.find { it.first == t.event }?.second ?: t.event
        "task" -> "タスクの変更"
        else -> listOf(
            when (t.mode) {
                // Show the wall time of the trigger's own zone, since that zone is what the label names.
                "once" -> "一度のみ " + runCatching {
                    OffsetDateTime.parse(t.at).atZoneSameInstant(ZoneId.of(t.timezone))
                        .format(java.time.format.DateTimeFormatter.ofPattern("yyyy/MM/dd HH:mm"))
                }.getOrElse { stamp(t.at) }
                "weekly" -> "毎週 " + t.weekdays.sorted().joinToString("・") { dayNames.getOrNull(it).orEmpty() } + " " + t.time
                "monthly" -> "毎月 " + (if (t.day == "-1") "末日" else t.day + "日") + " " + t.time
                "interval" -> intervalLabel(t.minutes)
                "cron" -> "cron " + t.cron
                else -> "毎日 " + t.time
            },
            if (windowed(t)) t.start + "〜" + t.end + "のみ" else "",
            // An interval without a time window does not depend on the zone.
            if (t.timezone == zone || (t.mode == "interval" && !windowed(t))) "" else t.timezone,
        ).filter { it.isNotBlank() }.joinToString("  ·  ")
    }
}

@Composable
internal fun Automations(client: MobileClient, open: (String) -> Unit, close: () -> Unit) {
    val online by client.online.collectAsStateWithLifecycle()
    var selected by remember(client) { mutableStateOf<String?>(null) }
    var create by remember(client) { mutableStateOf(false) }
    val action = rememberAction(client)
    fun up() { if (selected != null || create) { selected = null; create = false; action.refresh() } else close() }
    BackHandler { up() }
    if (create) {
        AutomationEditor(client, null, ::up)
    } else if (selected != null) {
        AutomationDetail(client, requireNotNull(selected), open, ::up)
    } else Column(Modifier.fillMaxSize()) {
        PageTitle("自動化", close) { action.refresh() }
        Button({ create = true }, enabled = online) { Text("自動化を作成") }
        if (!online) Notice("自動化の確認・変更には接続が必要です。")
        Load(client, online, action.revision, fetch = {
            client.get(AUTOMATIONS).obj().getJSONArray("automations").objects().onEach {
                it.required("id"); it.required("name"); it.flag("enabled"); triggerLabel(it)
            }
        }) { items ->
            LazyColumn(Modifier.fillMaxSize()) {
                if (items.isEmpty()) item { Notice("自動化は登録されていません。") }
                items(items) { automation ->
                    val last = automation.optJSONObject("last_run")
                    val next = if (automation.flag("enabled")) "次回 " + stamp(automation.stringOrNull("next_run_at")) else "停止中"
                    ItemRow(automation.required("name"), triggerLabel(automation),
                        next + (last?.let { "  ·  前回 " + stateName(it.label("state")) } ?: "")) {
                        selected = automation.required("id")
                    }
                }
            }
        }
    }
}

@Composable
private fun AutomationDetail(client: MobileClient, id: String, open: (String) -> Unit, back: () -> Unit) {
    val path = AUTOMATIONS + "/" + segment(id)
    val online by client.online.collectAsStateWithLifecycle()
    val action = rememberAction(client, id)
    var draft by remember { mutableStateOf<JSONObject?>(null) }
    var confirm by remember { mutableStateOf("") }
    val manual = remember(client, id) { AutomationRun(client, id) }
    draft?.let {
        BackHandler { draft = null }
        AutomationEditor(client, it) { draft = null; action.refresh() }
        return
    }
    Column(Modifier.fillMaxSize()) {
        PageTitle("自動化の詳細", back) { if (!action.busy) action.refresh() }
        ActionStatus(action)
        Load(client, id, online, action.revision, fetch = {
            val row = client.get(path).obj().also { if (it.required("id") != id) throw ProtocolError(); triggerLabel(it) }
            row to manual.pending()
        }) { (row, pending) ->
            val system = row.stringOrNull("system_key")
            val enabled = row.opt("enabled") == true
            val allowed = online && !action.busy
            Sheet {
                Section(row.label("name"))
                Text(row.label("goal"))
                Text(triggerLabel(row))
                Text(if (enabled) "次回　" + stamp(row.stringOrNull("next_run_at")) else "停止中")
                if (system != null) Notice("システム管理")
                if (pending != null) Notice("前回の受付を確認できていません。")
                Choices {
                    if (system == null || row.label("execution_mode") == "direct")
                        OutlinedButton({ action.run {
                            val saved = client.send("PATCH", path + "/state", JSONObject().put("enabled", !enabled)).obj()
                            if (saved.flag("enabled") == enabled) throw ProtocolError()
                            action.refresh()
                        } }, enabled = allowed) { Text(if (enabled) "停止" else "再開") }
                    if (system == null) {
                        OutlinedButton({ draft = row }, enabled = allowed) { Text("編集") }
                        // A paused automation cannot run; keep the reconcile action only for an unconfirmed request.
                        if (enabled || pending != null) Button({ confirm = "run" }, enabled = allowed && enabled) {
                            Text(if (pending == null) "今すぐ実行" else "前回の受付を照合")
                        }
                        if (pending != null) TextButton({ confirm = "new" }, enabled = allowed && enabled) {
                            Text("別の実行を開始")
                        }
                        TextButton({ confirm = "delete" }, enabled = allowed) { Text("削除") }
                    }
                }
                Section("実行履歴")
                Load(id, online, action.revision, fetch = { client.get(path + "/history").rows("runs") }) { rows ->
                    if (rows.isEmpty()) Text("まだ実行されていません。")
                    rows.forEach { run ->
                        val card = run.stringOrNull("chat_id") ?: run.stringOrNull("card_id")
                        ItemRow(stamp(run.stringOrNull("created_at")), run.label("error", "source"),
                            stateName(run.label("state")) + if (card == null) "" else "  ·  チャットを開く",
                            card?.let { { open("work/" + it) } })
                    }
                }
            }
            if (confirm.isNotBlank()) {
                val removal = confirm == "delete"
                val fresh = confirm == "new"
                val reconcile = !removal && !fresh && pending != null
                val title = when {
                    removal -> "自動化を削除"
                    fresh -> "別の実行を開始しますか？"
                    reconcile -> "前回の受付を照合"
                    else -> "今すぐ実行"
                }
                val note = when {
                    fresh -> "前回の依頼が実行中でも、新しい番号でもう一度実行します。"
                    reconcile -> "前回の依頼が未着の場合は、その依頼を実行します。"
                    else -> ""
                }
                Confirm(title, listOf(row.label("name"), note).filter { it.isNotBlank() }.joinToString("\n"),
                    if (removal) "削除" else if (reconcile) "照合して再送" else "実行", { confirm = "" }) {
                    action.run {
                        if (!client.online.value) throw ProtocolError()
                        if (removal) {
                            client.send("DELETE", path)
                            back()
                        } else {
                            try {
                                val status = manual.execute(pending, fresh) { requestId ->
                                    client.send("POST", path + "/run", JSONObject().put("request_id", requestId))
                                }
                                action.message = stateName(status)
                            } finally {
                                action.revision++
                            }
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun TriggerEditor(t: TriggerFields, set: (TriggerFields) -> Unit) {
    OptionPicker("条件", t.kind, listOf("schedule" to "日時", "event" to "イベント", "task" to "タスク")) {
        set(t.copy(kind = it))
    }
    when (t.kind) {
        "schedule" -> {
            OptionPicker("周期", t.mode, frequency) { set(t.copy(mode = it)) }
            when (t.mode) {
                "once" -> TextFieldLine("実行日時（YYYY-MM-DDThh:mm+09:00）", t.at, { set(t.copy(at = it)) })
                "interval" -> TextFieldLine("実行間隔（分）", t.minutes, { set(t.copy(minutes = it)) })
                "cron" -> TextFieldLine("cron 式（5項目）", t.cron, { set(t.copy(cron = it)) })
                else -> {
                    if (t.mode == "weekly") Choices {
                        dayNames.forEachIndexed { i, name ->
                            val on = i in t.weekdays
                            FilterChip(on, { set(t.copy(weekdays = if (on) t.weekdays - i else t.weekdays + i)) }, { Text(name) })
                        }
                    }
                    if (t.mode == "monthly") TextFieldLine("日付（1〜31、月末は -1）", t.day, { set(t.copy(day = it)) })
                    TextFieldLine("時刻（HH:mm）", t.time, { set(t.copy(time = it)) })
                }
            }
            TextFieldLine("タイムゾーン", t.timezone, { set(t.copy(timezone = it)) })
            TextFieldLine("許可時間帯の開始（任意）", t.start, { set(t.copy(start = it)) })
            TextFieldLine("許可時間帯の終了（任意）", t.end, { set(t.copy(end = it)) })
        }
        "event" -> {
            OptionPicker("対象", t.event, eventLabels) { set(t.copy(event = it, filters = emptyMap())) }
            eventFilters[t.event].orEmpty().forEach { key ->
                TextFieldLine(key + "（任意）", t.filters[key].orEmpty(), { set(t.copy(filters = t.filters + (key to it))) })
            }
            TextFieldLine("判定条件（任意）", t.condition, { set(t.copy(condition = it)) }, lines = 2)
        }
        "task" -> TextFieldLine("タスク ID（空欄ですべて）", t.taskId, { set(t.copy(taskId = it)) })
    }
}

@Composable
private fun Assignment(
    client: MobileClient, label: String, path: String, field: String, value: String, enabled: Boolean,
    changed: (String) -> Unit,
) {
    var selecting by remember { mutableStateOf(false) }
    var chosen by remember(client, path) { mutableStateOf<Pair<String, String>?>(null) }
    if (selecting) {
        Load(client, path, fetch = {
            client.get(path).rows(field).map { it.required("id") to it.label("name", "display_name", "title") }
        }) { options ->
            OptionPicker(label, value, listOf("" to "指定なし") + options) {
                if (enabled) {
                    chosen = options.find { row -> row.first == it }
                    changed(it)
                }
                selecting = false
            }
        }
        TextButton({ selecting = false }) { Text("選択を閉じる") }
    } else {
        val current = if (value.isBlank()) "指定なし" else chosen?.takeIf { it.first == value }?.second ?: value
        ItemRow(label, current, onClick = if (enabled) { { selecting = true } } else null)
    }
}

@Composable
private fun AutomationEditor(client: MobileClient, row: JSONObject?, close: () -> Unit) {
    val action = rememberAction(client, row)
    val online by client.online.collectAsStateWithLifecycle()
    val id = row?.stringOrNull("id")
    val createKey = remember { UUID.randomUUID().toString() }
    var name by remember { mutableStateOf(row?.label("name").orEmpty()) }
    var goal by remember { mutableStateOf(row?.label("goal").orEmpty()) }
    var trigger by remember { mutableStateOf(triggerFields(row)) }
    var enabled by remember { mutableStateOf(row?.opt("enabled") != false) }
    var mode by remember { mutableStateOf(row?.stringOrNull("execution_mode") ?: "card") }
    var steps by remember { mutableStateOf(row?.optJSONArray("steps")?.toString(2) ?: "[]") }
    var missed by remember { mutableStateOf(row?.stringOrNull("missed_policy") ?: "skip") }
    var overlap by remember { mutableStateOf(row?.stringOrNull("overlap_policy") ?: "skip") }
    var notify by remember { mutableStateOf(row?.stringOrNull("notify") ?: "failure") }
    var agent by remember { mutableStateOf(row?.label("agent_id").orEmpty()) }
    var project by remember { mutableStateOf(if (row != null) row.label("project_id") else client.projectId.value.orEmpty()) }
    var warning by remember { mutableStateOf<String?>(null) }
    BackHandler { if (!action.busy) close() }
    Column {
        PageTitle(if (id == null) "自動化を作成" else "自動化を編集", { if (!action.busy) close() })
        ActionStatus(action)
        Sheet {
            TextFieldLine("名前", name, { name = it })
            TextFieldLine("実行内容", goal, { goal = it }, lines = 3)
            ToggleLine("有効にする", enabled, !action.busy) { enabled = it }
            Section("実行条件")
            TriggerEditor(trigger) { trigger = it }
            Section("実行先")
            OptionPicker("方式", mode, listOf("card" to "チャット", "direct" to "直接実行")) { mode = it }
            Assignment(client, "プロジェクト", "/api/projects", "projects", project, !action.busy && online) { project = it }
            Assignment(client, "エージェント", "/api/agents", "agents", agent, !action.busy && online) { agent = it }
            if (mode == "direct") TextFieldLine("固定工程（JSON 配列）", steps, { steps = it }, lines = 3)
            OptionPicker("未実行時", missed, listOf("skip" to "見送る", "run_latest" to "最新を実行")) { missed = it }
            OptionPicker("重複時", overlap, listOf("skip" to "見送る", "wait" to "待つ")) { overlap = it }
            if (mode == "direct") OptionPicker("通知", notify, listOf("none" to "なし", "failure" to "失敗時", "all" to "すべて")) { notify = it }
            Notice(warning)
            Button({
                val data = runCatching {
                    require(name.isNotBlank() && goal.isNotBlank())
                    JSONObject().put("name", name.trim()).put("goal", goal.trim()).put("enabled", enabled)
                        .put("trigger", trigger.request()).put("execution_mode", mode)
                        .put("missed_policy", missed).put("overlap_policy", overlap).put("notify", if (mode == "direct") notify else "none")
                        .put("steps", if (mode == "direct") JSONArray(steps) else JSONArray())
                        .put("project_id", project.trim().ifBlank { null })
                        .put("agent_id", agent.trim().ifBlank { null })
                }.getOrNull()
                warning = if (data == null) "名前、実行内容、時刻と実行先を確認してください。" else null
                if (data != null) action.run {
                    if (!client.online.value) throw ProtocolError()
                    val saved = if (id == null) client.send("POST", AUTOMATIONS, data, mapOf("request_id" to createKey))
                        else client.send("PUT", AUTOMATIONS + "/" + segment(id), data)
                    saved.obj().required("id")
                    close()
                }
            }, enabled = online && !action.busy) { Text("保存") }
        }
    }
}
