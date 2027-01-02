package com.aoitalk.mobile.character

import androidx.compose.foundation.layout.*
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import androidx.compose.ui.window.Dialog
import com.aoitalk.mobile.*
import kotlin.math.roundToInt

@Composable
private fun Toggle(label: String, value: Boolean, enabled: Boolean, change: (Boolean) -> Unit) {
    Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
        Text(label, Modifier.weight(1f))
        Switch(value, change, enabled = enabled, modifier = Modifier.semantics { contentDescription = label })
    }
}

@Composable
private fun Scale(label: String, value: Int, enabled: Boolean, change: (Int) -> Unit) {
    Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
        Text("$label　$value", Modifier.weight(1.1f), style = MaterialTheme.typography.bodyMedium)
        Slider(value.toFloat(), { change(it.roundToInt()) }, Modifier.weight(1f)
            .semantics { contentDescription = label }, enabled = enabled, valueRange = 0f..100f)
    }
}

@Composable
internal fun PolicyForm(
    data: CharacterState, locked: Boolean, dirty: (Boolean) -> Unit, save: (Policy, org.json.JSONObject?) -> Unit,
) {
    val initial = data.policy
    var draft by remember { mutableStateOf(initial) }
    var source by remember { mutableStateOf(data.policySource) }
    var budget by remember { mutableStateOf(initial.budget.toString()) }
    var interval by remember { mutableStateOf(initial.interval.toString()) }
    val maximum = budget.toIntOrNull()?.takeIf { it in 0..8192 }
    val frequency = interval.toIntOrNull()?.takeIf { it in 1..32 }
    val modified = initial != draft || maximum != initial.budget || frequency != initial.interval ||
        source?.toString() != data.policySource?.toString()
    val accepted = source?.let(::settingsValid) != false
    LaunchedEffect(modified) { dirty(modified) }

    Sheet {
        Heading("この会話での動作")
        Toggle("採用した発言を記録して応答に反映", draft.enabled, !locked) { draft = draft.copy(enabled = it) }
        Notice("有効にする前の発言は取り込みません。記録を止めても既存の履歴は残ります。")
        if (data.group) {
            Toggle("この話者を在席にする", draft.present, !locked) { draft = draft.copy(present = it) }
        }
        TextFieldLine("背景文の上限（0〜8192文字）", budget, { budget = it }, enabled = !locked)
        if (maximum == null) Notice("0から8192までの整数を入力してください。")
        source?.let { policy -> VelliumForm(policy, data.group, locked) { source = it } }
        val vellium = source?.opt("engine") == "vellium"
        if (!vellium) Toggle("要約モデル（ローカル／無料枠）で自動分析", draft.auto, !locked) {
            draft = draft.copy(auto = it)
            if (!it && frequency == null) interval = initial.interval.toString()
        }
        if (draft.auto && !vellium) {
            TextFieldLine("分析間隔（1〜32応答）", interval, { interval = it }, enabled = !locked)
            if (frequency == null) Notice("1から32までの整数を入力してください。")
        }
        HorizontalDivider()
        Heading("人格の設定")
        if (vellium) Notice("以下の人格の値はこのキャラクターとのすべての会話に共通です。")
        Toggle("経験による人格変化を許可", draft.development, !locked) {
            draft = draft.copy(development = it)
        }
        for ((key, label) in traits) {
            Scale(label, draft.values[key] ?: 50, !locked) {
                draft = draft.copy(values = draft.values + (key to it))
            }
            Toggle(label + "を固定", key in draft.fixed, !locked) { fixed ->
                draft = draft.copy(fixed = if (fixed) draft.fixed + key else draft.fixed - key)
            }
            HorizontalDivider()
        }
        Buttons {
            Button({
                if (maximum != null && frequency != null) save(draft.copy(budget = maximum, interval = frequency), source)
            }, enabled = modified && !locked && accepted && maximum != null && frequency != null) { Text("設定を保存") }
            TextButton({
                draft = initial
                source = data.policySource
                budget = initial.budget.toString()
                interval = initial.interval.toString()
            }, enabled = modified && !locked) { Text("変更を戻す") }
        }
    }
}

@Composable
internal fun ObservationForm(
    target: ObservationEditor, busy: Boolean, outdated: Boolean, notice: String?,
    close: () -> Unit, save: (Change) -> Unit,
) {
    val record = target.origin.changes.getOrNull(target.index)
    val memory = record == null || record.opt("kind") == "memory"
    val original = record?.stringOrNull("text").orEmpty()
    val originalCategory = record?.stringOrNull("category") ?: "episodic"
    val originalImportance = record?.optInt("importance", 70) ?: 70
    val originalConfidence = record?.optInt("confidence", 90) ?: 90
    var text by remember { mutableStateOf(original) }
    var category by remember { mutableStateOf(originalCategory) }
    var importance by remember { mutableIntStateOf(originalImportance) }
    var confidence by remember { mutableIntStateOf(originalConfidence) }
    var confirm by remember { mutableStateOf(false) }
    val edited = text != original || category != originalCategory || importance != originalImportance || confidence != originalConfidence
    val valid = text.isNotBlank() && text.toByteArray().size <= 4096
    fun dismiss() {
        if (busy) return
        if (edited) confirm = true else close()
    }

    com.aoitalk.mobile.InPlace(null, ::dismiss, bar = false, scroll = false) {
        Surface(shape = MaterialTheme.shapes.large) {
            Column(Modifier.fillMaxWidth().verticalScroll(rememberScrollState()).imePadding().padding(16.dp),
                verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Heading(if (record == null) "記憶を追加" else "観察を訂正")
                TextFieldLine("観察内容", text, { text = it }, 4, enabled = !busy)
                if (text.isNotEmpty() && !valid) Notice("空白だけの文を避け、4,096バイト以内に収めてください。")
                if (memory) {
                    OptionPicker("分類", category, categories.toList()) { if (!busy) category = it }
                    Scale("重要度", importance, !busy) { importance = it }
                    Scale("確信度", confidence, !busy) { confidence = it }
                }
                if (busy) LinearProgressIndicator(Modifier.fillMaxWidth())
                Notice(notice)
                Buttons {
                    TextButton(::dismiss, enabled = !busy) { Text("キャンセル") }
                    Button({
                        val changes = target.origin.corrected(target.index, text, category, confidence, importance)
                        save(Change.Replace(target.origin, changes))
                    }, enabled = !busy && !outdated && valid && edited) { Text("観察を保存") }
                }
            }
        }
    }
    if (confirm) Confirm("未保存の観察を破棄しますか？", "破棄", { confirm = false }, close)
}
