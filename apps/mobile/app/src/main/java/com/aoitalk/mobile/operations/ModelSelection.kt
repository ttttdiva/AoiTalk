package com.aoitalk.mobile.operations

import androidx.compose.foundation.layout.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import com.aoitalk.mobile.*
import org.json.JSONArray
import org.json.JSONObject

internal val selectionRoles = listOf(
    "desk" to "窓口・チャット", "design" to "設計",
    "research" to "調査・情報収集", "coding" to "実装", "worker" to "外部担当・自動化", "verify" to "検証", "review" to "独立レビュー",
    "secretary" to "秘書", "librarian" to "司書",
)

internal fun policyLabel(role: String): String = selectionRoles.firstOrNull { it.first == role }?.second ?: role

internal data class RoleDraft(
    val groups: List<List<String>>,
    /** 会話・設計・秘書・司書だけが持つ。ほかの用途は、難しさで決まる。 */
    val minimum: String?,
    val efforts: Map<String, String>,
    val banned: List<String>,
    val reserve: List<String>,
) {
    val validMinimum get() = minimum == null || (minimum.toIntOrNull() ?: -1) in 0..100
    val valid get() = validMinimum &&
        groups.flatten().size <= 500 && groups.none { it.isEmpty() } &&
        groups.flatten().let { it.size == it.distinct().size } && reserve.none { it in banned }
}

private fun roleGroups(orders: JSONObject, role: String): List<List<String>> {
    val values = orders.getJSONArray(role)
    return List(values.length()) { i ->
        val group = values.getJSONArray(i)
        List(group.length()) { j -> group.getString(j) }
    }
}

internal fun roleDraft(original: JSONObject, role: String): RoleDraft {
    val settings = original.getJSONObject("roles").getJSONObject(role)
    val efforts = settings.getJSONObject("efforts")
    return RoleDraft(
        roleGroups(original.getJSONObject("role_order"), role), if (settings.has("minimum")) settings.getInt("minimum").toString() else null,
        efforts.keys().asSequence().associateWith { efforts.getString(it) },
        settings.strings("banned"), settings.strings("reserve"),
    )
}

internal fun selectionRequest(previous: JSONObject, role: String, draft: RoleDraft): JSONObject {
    require(previous.getInt("version") == 2 && previous.getJSONObject("role_order").has(role) && draft.valid)
    val expected = JSONObject()
    for (key in listOf("version", "role_order", "roles")) {
        expected.put(key, previous.get(key))
    }
    val settings = JSONObject(expected.toString())
    settings.getJSONObject("role_order").put(role, JSONArray(draft.groups))
    val rule = settings.getJSONObject("roles").getJSONObject(role)
    if (draft.minimum != null) rule.put("minimum", draft.minimum.toInt())
    rule.put("efforts", JSONObject(draft.efforts))
        .put("banned", JSONArray(draft.banned)).put("reserve", JSONArray(draft.reserve))
    return JSONObject().put("expected", expected).put("settings", settings)
}

@Composable
internal fun SelectionEditor(
    client: MobileClient, original: JSONObject, catalog: JSONObject, ledger: List<JSONObject>,
    admin: Boolean, saved: () -> Unit,
) {
    val roles = selectionRoles.filter { original.optJSONObject("roles")?.has(it.first) == true }
    if (original.optInt("version") != 2 || roles.isEmpty()) {
        Notice("選出ルールの形式が未対応です。")
        return
    }
    val action = rememberAction(client, original)
    val disabled = remember(ledger) {
        ledger.groupBy { it.required("model_id") }.filterValues { routes -> routes.all { it.modelDisabled } }.keys
    }
    val names = remember(catalog, disabled) {
        catalog.keys().asSequence().associateWith {
            (catalog.getJSONObject(it).stringOrNull("label") ?: it).modelLabel(it in disabled)
        }
            .toList().sortedBy { it.second }.toMap()
    }
    val available = names.filterKeys { id -> ledger.any { it.opt("model_id") == id && !it.modelDisabled } }
    var role by androidx.compose.runtime.saveable.rememberSaveable(roles) { mutableStateOf(roles.first().first) }
    val initial = remember(original, role) { roleDraft(original, role) }
    var draft by remember(original, role) { mutableStateOf(initial) }
    val canEdit = admin && !action.busy
    val groups = draft.groups
    Sheet {
        if (draft == initial && !action.busy) OptionPicker("選出する用途", role, roles) { role = it }
        else if (!action.busy) ToolRow(roles.first { it.first == role }.second + "（未保存）", "変更を取り消す") { draft = initial }
        draft.minimum?.let { minimum ->
            TextFieldLine("必要性能（0〜100）", minimum, { draft = draft.copy(minimum = it) }, enabled = canEdit)
        }
        Section("モデルの優先順位")
        if (groups.isEmpty()) Text("自動", style = MaterialTheme.typography.bodyMedium)
        groups.forEachIndexed { index, group ->
            Text("第${index + 1}候補", style = MaterialTheme.typography.titleSmall)
            group.forEach { item ->
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Text(listOfNotNull(names[item] ?: item, draft.efforts[item]).joinToString("  "), Modifier.weight(1f))
                    if (canEdit) TextButton({
                        draft = draft.copy(groups = groups.map { it - item }.filter(List<String>::isNotEmpty))
                    }) { Text("外す") }
                }
            }
            if (canEdit) Choices {
                if (index > 0) TextButton({
                    draft = draft.copy(groups = groups.toMutableList().apply { add(index - 1, removeAt(index)) })
                }) { Text("上へ") }
                if (index + 1 < groups.size) TextButton({
                    draft = draft.copy(groups = groups.toMutableList().apply { add(index + 1, removeAt(index)) })
                }) { Text("下へ") }
                if (index > 0) TextButton({
                    draft = draft.copy(groups = groups.toMutableList().apply { this[index - 1] = this[index - 1] + removeAt(index) })
                }) { Text("上と同順位にする") }
            }
            HorizontalDivider()
        }
        val defaults = original.optJSONObject("default_order")
        if (canEdit && defaults?.optJSONArray(role) != null) {
            OutlinedButton({
                draft = draft.copy(groups = roleGroups(defaults, role).map { it - disabled }.filter { it.isNotEmpty() })
            }) { Text("既定の順序に戻す") }
        }
        val remaining = available.filterKeys { it !in groups.flatten() && it !in draft.banned && it !in draft.reserve &&
            it != "gpt-dots" }
        if (canEdit && remaining.isNotEmpty()) {
            var target by remember(role, groups) { mutableStateOf("new") }
            if (groups.isNotEmpty()) OptionPicker("追加先", target, listOf("new" to "新しい順位") + groups.indices.map {
                it.toString() to "第${it + 1}候補と同順位"
            }) { target = it }
            OptionPicker("モデルを追加", "", remaining.toList()) { id ->
                val rank = target.toIntOrNull()
                draft = draft.copy(groups = if (rank == null) groups + listOf(listOf(id))
                    else groups.mapIndexed { index, group -> if (index == rank) group + id else group })
            }
        }
        Section("モデル別の扱い")
        if (draft.banned.isNotEmpty()) Text("禁止　" + draft.banned.joinToString("、") { names[it] ?: it })
        if (draft.reserve.isNotEmpty()) Text("予備　" + draft.reserve.joinToString("、") { names[it] ?: it })
        if (available.isNotEmpty()) {
            var id by remember(role, available) { mutableStateOf(groups.flatten().firstOrNull { it in available } ?: available.keys.first()) }
            OptionPicker("モデル", id, available.toList()) { id = it }
            val options = ledger.filter { !it.modelDisabled && it.opt("model_id") == id }.flatMap {
                it.strings("priority_effort_options") + listOfNotNull(it.optJSONObject("route")?.stringOrNull("effort"))
            }.distinct()
            if (options.isNotEmpty() && canEdit) {
                OptionPicker("推論強度", draft.efforts[id].orEmpty(), listOf("" to "経路の既定") + options.map { it to it }) {
                    draft = draft.copy(efforts = if (it.isEmpty()) draft.efforts - id else draft.efforts + (id to it))
                }
            }
            val state = if (id in draft.banned) "禁止" else if (id in draft.reserve) "予備" else "通常"
            Choices {
                listOf("通常", "予備", "禁止").forEach { option ->
                    FilterChip(state == option, {
                        draft = draft.copy(
                            banned = if (option == "禁止") draft.banned + id else draft.banned - id,
                            reserve = if (option == "予備") draft.reserve + id else draft.reserve - id,
                            groups = if (option == "通常") groups else groups.map { it - id }.filter { it.isNotEmpty() },
                        )
                    }, { Text(option) }, enabled = canEdit && state != option)
                }
            }
        }
        if (!draft.validMinimum) Notice("必要性能は0〜100の整数で入力してください。")
        ActionStatus(action)
        if (admin) Button({
            val request = selectionRequest(original, role, draft)
            action.run {
                saveModelSettings(client, "model_selection", request)
                saved()
            }
        }, enabled = canEdit && draft.valid && draft != initial) { Text("選出ルールを保存") }
    }
}
