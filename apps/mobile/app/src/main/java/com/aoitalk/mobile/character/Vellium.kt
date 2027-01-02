package com.aoitalk.mobile.character

import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import com.aoitalk.mobile.*
import org.json.JSONArray
import org.json.JSONObject
import kotlin.math.roundToInt

// Same labels as the Web state screen (apps/web/src/features/characters/State.tsx).
internal val velliumEmotions = emotions + mapOf(
    "valence" to "快・不快", "arousal" to "覚醒度", "dominance" to "主導性", "energy" to "活力", "stress" to "ストレス",
    "happiness" to "幸福感", "anxiety" to "不安", "jealousy" to "嫉妬", "excitement" to "興奮", "frustration" to "苛立ち",
    "loneliness" to "孤独感", "boredom" to "退屈",
)
internal val velliumRelations = attitudes + mapOf(
    "attachment" to "愛着", "respect" to "尊敬", "attraction" to "魅力", "comfort" to "安心感", "familiarity" to "親密さ",
    "suspicion" to "疑念", "fear" to "恐れ", "loyalty" to "忠誠心", "rivalry" to "対抗心",
)
private val velliumEvents = mapOf(
    "memory" to "記憶", "emotion" to "感情", "relationship" to "関係", "belief" to "信念", "goal" to "目標",
    "reflection" to "内省", "development" to "成長", "trait" to "人格の変化", "trait_note" to "成長の記録", "time" to "時間経過",
)

private fun percent(value: Double) = (value * 100).roundToInt()
private fun JSONObject.list(key: String): List<JSONObject> = optJSONArray(key)?.objects().orEmpty()
private fun JSONObject.levels(key: String): List<Pair<String, Int>> = optJSONObject(key)?.let { levels ->
    levels.keys().asSequence().mapNotNull { name ->
        levels.optDouble(name).takeIf { it.isFinite() }?.let { name to percent(it) }
    }.toList()
}.orEmpty()
private fun JSONArray?.texts(): List<String> = this?.let { array -> List(array.length()) { array.optString(it) } }.orEmpty()

/** A read-only summary of the Vellium inspector (projection.vellium), mirroring the Web VelliumState. */
internal data class VelliumSummary(
    val analyzed: Int,
    val salient: List<Pair<String, Int>>,
    val mood: Int?,
    val moodSummary: String,
    val emotions: List<Pair<String, Int>>,
    val traits: List<Pair<String, Int>>,
    val baseTraits: List<Pair<String, Int>>,
    val locked: Set<String>,
    val growth: List<String>,
    val relations: List<Relation>,
    val memories: List<Memory>,
    val beliefs: List<Record>,
    val goals: List<Record>,
    val history: List<Record>,
    val context: String,
    val contextTokens: Int,
) {
    data class Relation(val name: String, val interactions: Int, val note: String, val levels: List<Pair<String, Int>>)
    data class Memory(val text: String, val tags: String, val anchor: String?)
    data class Record(val label: String, val text: String, val detail: String, val anchor: String?)

    companion object {
        fun decode(view: JSONObject): VelliumSummary {
            val state = view.optJSONObject("state") ?: JSONObject()
            val emotionState = state.optJSONObject("emotions") ?: JSONObject()
            val data = view.optJSONObject("data") ?: JSONObject()
            val profile = view.optJSONObject("profile") ?: JSONObject()
            val context = view.optJSONObject("context") ?: JSONObject()
            val included = context.optJSONArray("includedMemoryIds").texts().toSet()
            val development = state.optJSONObject("development") ?: JSONObject()
            fun anchor(row: JSONObject) = row.stringOrNull("anchorMessageId")
            return VelliumSummary(
                analyzed = data.optJSONArray("done")?.length() ?: 0,
                salient = view.list("salient").mapNotNull { row ->
                    row.stringOrNull("key")?.let { key -> key to percent(row.optDouble("value", 0.0)) }
                },
                mood = emotionState.optDouble("mood").takeIf { it.isFinite() }?.let(::percent),
                moodSummary = state.optString("moodSummary"),
                emotions = emotionState.levels("values"),
                traits = development.levels("effective"),
                baseTraits = profile.levels("traits"),
                locked = profile.optJSONArray("lockedTraits").texts().toSet(),
                growth = development.list("notes").map { it.optString("note") }.filter(String::isNotBlank),
                relations = state.list("relationships").map { row ->
                    Relation(row.stringOrNull("targetName") ?: row.optString("target"), row.optInt("interactions"),
                        row.optString("lastInterpretation"), row.levels("effective"))
                },
                memories = data.list("memories").map { row ->
                    val tags = listOfNotNull(row.stringOrNull("sceneLabel"),
                        "重要度 " + percent(row.optDouble("importance", 0.0)),
                        "確信度 " + percent(row.optDouble("confidence", 0.0)),
                        "固定".takeIf { row.opt("pinned") == true },
                        "背景文に採用".takeIf { row.optString("id") in included })
                    Memory(row.optString("content"), tags.joinToString("　"), anchor(row))
                },
                beliefs = data.list("beliefs").map { row ->
                    Record("信念　確信度 " + percent(row.optDouble("confidence", 0.0)), row.optString("statement"), "", anchor(row))
                },
                goals = data.list("goals").map { row ->
                    Record("目標　優先度 " + percent(row.optDouble("priority", 0.0)), row.optString("title"),
                        row.optString("description"), anchor(row))
                },
                history = data.list("events").sortedWith(
                    compareByDescending<JSONObject> { it.optInt("position") }.thenByDescending { it.optInt("seq") },
                ).map { row ->
                    Record("発言 " + row.optInt("position") + "　" + (velliumEvents[row.optString("kind")] ?: row.optString("kind")) +
                        (if (row.opt("reverted") == true) "（取消済み）" else ""), row.optString("reason"), "", anchor(row))
                },
                context = context.optString("text"),
                contextTokens = context.optInt("usedTokens"),
            )
        }
    }
}

@Composable
private fun Levels(values: List<Pair<String, Int>>, labels: Map<String, String>, signed: Boolean) {
    values.forEach { (key, value) ->
        Row(Modifier.fillMaxWidth().padding(vertical = 4.dp), verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            Text(labels[key] ?: key, Modifier.weight(1.5f), style = MaterialTheme.typography.bodyMedium)
            LinearProgressIndicator(progress = { (if (signed) (100 + value) / 200f else value / 100f).coerceIn(0f, 1f) },
                modifier = Modifier.weight(1f))
            Text(value.toString(), style = MaterialTheme.typography.labelMedium)
        }
    }
}

@Composable
private fun Title(text: String) {
    Text(text, Modifier.fillMaxWidth().padding(top = 12.dp, bottom = 4.dp),
        style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.SemiBold)
}

@Composable
private fun Fold(label: String, content: @Composable ColumnScope.() -> Unit) {
    var open by remember { mutableStateOf(false) }
    TextButton({ open = !open }) { Text((if (open) "▾ " else "▸ ") + label) }
    if (open) Column(Modifier.fillMaxWidth().padding(start = 8.dp), content = content)
}

/** Read-only Vellium state: emotions, personality, relationships, memories, initial beliefs and goals, history and context. */
@Composable
internal fun VelliumState(
    data: CharacterState, locked: Boolean, analyze: () -> Unit, open: ((String, String) -> Unit)?,
) {
    val view = data.vellium
    if (view == null) {
        Notice("この会話では Vellium の状態処理を停止しているか、状態を取得できませんでした。")
        return
    }
    val summary = remember(view) { VelliumSummary.decode(view) }
    var filter by remember { mutableStateOf("") }
    val memories = remember(summary, filter) { summary.memories.filter { it.text.contains(filter.trim(), ignoreCase = true) } }
    val last = data.origins.lastOrNull()
    @Composable
    fun Jump(anchor: String?) {
        if (open != null && anchor != null) TextButton({ open(data.session, anchor) }, enabled = !locked) { Text("発言を確認") }
    }
    LazyColumn(Modifier.fillMaxSize(), contentPadding = PaddingValues(bottom = 22.dp)) {
        item {
            OutlinedButton(analyze, enabled = !locked && data.policy.present && last?.role == "assistant" && last.inspectable) {
                Text("最後の応答を分析")
            }
            if (data.status == "failed") Notice("前回の分析に失敗しました。次の応答でもう一度分析します。")
            Title("感情と気分")
            Text("分析済みの発言 " + summary.analyzed + "件", style = MaterialTheme.typography.labelMedium)
            summary.salient.forEach { (key, value) -> Text("目立つ感情　" + (velliumEmotions[key] ?: key) + " " + value) }
            summary.mood?.let { Levels(listOf("mood" to it), mapOf("mood" to "長期の気分"), signed = true) }
            Fold("感情の内訳") {
                if (summary.moodSummary.isNotBlank()) Text(summary.moodSummary)
                Levels(summary.emotions, velliumEmotions, signed = true)
            }
            Title("人格と成長")
            Levels(summary.traits, traits.mapValues { (key, label) -> if (key in summary.locked) "$label（固定）" else label }, signed = false)
            Fold("基本の人格") { Levels(summary.baseTraits, traits, signed = false) }
            summary.growth.forEach { Text(it) }
            Title("人物との関係")
            if (summary.relations.isEmpty()) Notice("記録はありません。")
        }
        items(summary.relations) { row ->
            Fold(row.name + "　交流 " + row.interactions + "回") {
                if (row.note.isNotBlank()) Text(row.note)
                Levels(row.levels, velliumRelations, signed = false)
            }
        }
        item {
            Title("記憶")
            TextFieldLine("記憶を絞り込む", filter, { filter = it })
            if (memories.isEmpty()) Notice("該当する記憶はありません。")
        }
        items(memories) { row ->
            Column(Modifier.padding(vertical = 8.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                Text(row.tags, style = MaterialTheme.typography.labelMedium, color = MaterialTheme.colorScheme.primary)
                Text(row.text)
                Jump(row.anchor)
            }
            HorizontalDivider()
        }
        item {
            Title("信念と目標の初期記録")
            if (summary.beliefs.isEmpty() && summary.goals.isEmpty()) Notice("記録はありません。")
        }
        items(summary.beliefs + summary.goals) { row ->
            Column(Modifier.padding(vertical = 6.dp)) {
                Text(row.label, style = MaterialTheme.typography.labelMedium, color = MaterialTheme.colorScheme.primary)
                Text(row.text)
                if (row.detail.isNotBlank()) Text(row.detail, style = MaterialTheme.typography.bodySmall)
                Jump(row.anchor)
            }
        }
        item {
            Fold("変化履歴　" + summary.history.size + "件") {
                summary.history.forEach { row ->
                    Text(row.label, style = MaterialTheme.typography.labelMedium)
                    if (row.text.isNotBlank()) Text(row.text)
                    Jump(row.anchor)
                }
            }
            Fold("会話で参照する背景文　約" + summary.contextTokens + "トークン") {
                Text(summary.context.ifBlank { "背景文はありません。" })
            }
        }
    }
}
