package com.aoitalk.mobile.character

import androidx.compose.foundation.layout.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import com.aoitalk.mobile.*
import org.json.JSONArray
import org.json.JSONObject

// Same labels and ranges as the Web settings (apps/web/src/features/characters/VelliumSettings.tsx, VelliumTools.tsx).
private val chatModes = listOf("rp" to "ロールプレイ", "light_rp" to "軽いロールプレイ", "pure_chat" to "通常の会話（状態処理なし）")
private val modes = listOf("lightweight" to "軽量", "balanced" to "標準", "advanced" to "詳細")
private val layers = listOf("engine" to "エンジン", "profile" to "キャラクター", "session" to "この会話")
private val parts = listOf("personality" to "人格", "memory" to "記憶", "emotions" to "感情", "relationships" to "関係",
    "beliefs" to "信念", "goals" to "目標", "reflection" to "振り返り", "development" to "成長")

internal data class Limit(val path: List<String>, val label: String, val range: IntRange, val unset: Int)
internal val velliumLimits = listOf(
    Limit(listOf("vellium", "engine", "contextTokenBudget"), "背景文の上限（トークン）", 120..4000, 700),
    Limit(listOf("vellium", "engine", "retrievalTopK"), "検索する記憶の件数", 1..20, 6),
    Limit(listOf("vellium", "engine", "analysisEveryTurns"), "分析の間隔（応答数、0 でモードの既定値）", 0..20, 0),
    Limit(listOf("vellium", "engine", "reflectionEveryMessages"), "振り返りの間隔（発言数、0 でモードの既定値）", 0..500, 0),
    Limit(listOf("vellium", "engine", "preAnalysisTimeoutMs"), "返事の前に気持ちを見積もる時間の上限（ミリ秒）", 1000..60000, 8000),
    Limit(listOf("vellium", "engine", "analysisMaxTokens"), "分析の出力の上限（トークン）", 256..8000, 1400),
)
internal val delegationLimits = listOf(
    Limit(listOf("tools", "delegation_limit"), "1日の依頼の上限（件）", 0..20, 0),
    Limit(listOf("tools", "delegation_budget"), "1日のトークン予算", 0..10_000_000, 0),
    Limit(listOf("tools", "min_interval_secs"), "次の依頼までの間隔（秒）", 0..604_800, 0),
)

internal fun JSONObject.at(path: List<String>): Any? =
    path.dropLast(1).fold(this as JSONObject?) { node, key -> node?.optJSONObject(key) }?.opt(path.last())

/** A copy with one nested value replaced. The original is never changed. */
internal fun JSONObject.with(path: List<String>, value: Any): JSONObject {
    val copy = JSONObject(toString())
    var node = copy
    for (key in path.dropLast(1)) node = node.optJSONObject(key) ?: JSONObject().also { child -> node.put(key, child) }
    node.put(path.last(), value)
    return copy
}

internal fun settingsValid(policy: JSONObject): Boolean = (velliumLimits + delegationLimits).all { limit ->
    when (val value = policy.at(limit.path)) {
        null, JSONObject.NULL -> true
        is Int -> value in limit.range
        else -> false
    }
}

@Composable
private fun Flag(label: String, value: Boolean, enabled: Boolean, change: (Boolean) -> Unit) {
    Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
        Text(label, Modifier.weight(1f))
        Switch(value, change, enabled = enabled, modifier = Modifier.semantics { contentDescription = label })
    }
}

/** The engine choice and every Vellium setting of the Web state screen, on the policy as the server returned it. */
@Composable
internal fun VelliumForm(policy: JSONObject, group: Boolean, locked: Boolean, change: (JSONObject) -> Unit) {
    val vellium = policy.opt("engine") == "vellium"
    fun text(vararg path: String, unset: String = "") = (policy.at(path.toList()) as? String) ?: unset
    fun flag(vararg path: String, unset: Boolean) = (policy.at(path.toList()) as? Boolean) ?: unset
    fun put(value: Any, vararg path: String) = change(policy.with(path.toList(), value))

    @Composable
    fun Number(limit: Limit) {
        val saved = policy.at(limit.path) as? Int ?: limit.unset
        var draft by remember(saved) { mutableStateOf(saved.toString()) }
        TextFieldLine(limit.label, draft, {
            draft = it
            it.toIntOrNull()?.takeIf { number -> number in limit.range }?.let { number -> change(policy.with(limit.path, number)) }
        }, enabled = !locked)
        if (draft.toIntOrNull()?.let { it in limit.range } != true) Notice("${limit.range.first}から${limit.range.last}までの整数を入力してください。")
    }

    OptionPicker("状態エンジン", if (vellium) "vellium" else "classic", listOf("classic" to "従来のエンジン", "vellium" to "Vellium")) {
        if (!locked) put(it, "engine")
    }
    if (!vellium) return
    Heading("Vellium の動作")
    OptionPicker("会話の種類", text("vellium", "chatMode", unset = "rp"), chatModes) { if (!locked) put(it, "vellium", "chatMode") }
    OptionPicker("動作モード", text("vellium", "engine", "mode", unset = "balanced"), modes) {
        if (!locked) put(it, "vellium", "engine", "mode")
    }
    OptionPicker("この会話の動作モード", text("vellium", "session", "mode"), listOf("" to "エンジンに従う") + modes) {
        if (!locked) put(it.ifBlank { JSONObject.NULL }, "vellium", "session", "mode")
    }
    OptionPicker("この会話での軽いロールプレイ", (policy.at(listOf("vellium", "session", "lightRp")) as? Boolean)?.toString().orEmpty(),
        listOf("" to "エンジンに従う", "true" to "有効", "false" to "無効")) {
        if (!locked) put(if (it.isBlank()) JSONObject.NULL else it.toBoolean(), "vellium", "session", "lightRp")
    }
    Flag("ロールプレイの会話で最初から有効にする", flag("vellium", "engine", "enableForNewChats", unset = true), !locked) {
        put(it, "vellium", "engine", "enableForNewChats")
    }
    Flag("軽いロールプレイでも動かす", flag("vellium", "engine", "runInLightRp", unset = false), !locked) {
        put(it, "vellium", "engine", "runInLightRp")
    }
    Flag("会話をしていない実際の時間でも感情を落ち着かせる", flag("vellium", "engine", "realTimeDecay", unset = false), !locked) {
        put(it, "vellium", "engine", "realTimeDecay")
    }
    velliumLimits.forEach { Number(it) }

    Heading("機能ごとの設定")
    var layer by remember { mutableStateOf("engine") }
    Buttons {
        layers.forEach { (key, label) -> FilterChip(layer == key, { layer = key }, { Text(label) }) }
    }
    Notice("「エンジン」はすべての会話、「キャラクター」はこのキャラクターとのすべての会話、「この会話」はこの会話だけに効きます。3つすべてで許可した機能が動きます。")
    Flag("有効化", flag("vellium", layer, "enabled", unset = true), !locked) { put(it, "vellium", layer, "enabled") }
    parts.forEach { (key, label) ->
        Flag(label, flag("vellium", layer, "subsystems", key, unset = true), !locked) { put(it, "vellium", layer, "subsystems", key) }
    }

    Heading("指示文と言語")
    TextFieldLine("返答の言語", text("vellium", "responseLanguage"), { put(it.take(80), "vellium", "responseLanguage") }, enabled = !locked)
    TextFieldLine("作者ノート", text("vellium", "authorNote"), { put(it.take(4096), "vellium", "authorNote") }, 3, enabled = !locked)
    TextFieldLine("基本の指示（空欄で標準）", text("vellium", "defaultSystemPrompt"), {
        put(it.take(16384).ifBlank { JSONObject.NULL }, "vellium", "defaultSystemPrompt")
    }, 3, enabled = !locked)
    TextFieldLine("通常の会話の指示（空欄で標準）", text("vellium", "pureChatSystemPrompt"), {
        put(it.take(16384).ifBlank { JSONObject.NULL }, "vellium", "pureChatSystemPrompt")
    }, 3, enabled = !locked)

    Heading("キャラクターが使える道具")
    val search = (policy.at(listOf("tools", "allowed")) as? JSONArray)?.length()?.let { it > 0 } == true
    Flag("Web 検索", search, !locked) { put(if (it) JSONArray(listOf("web_search")) else JSONArray(), "tools", "allowed") }
    val delegation = flag("tools", "delegation", unset = false)
    Flag("重い作業をエージェントへ依頼する", delegation, !locked) { put(it, "tools", "delegation") }
    if (delegation) delegationLimits.forEach { Number(it) }
}
