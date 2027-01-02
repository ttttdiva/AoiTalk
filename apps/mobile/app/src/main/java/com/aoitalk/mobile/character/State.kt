package com.aoitalk.mobile.character

import com.aoitalk.mobile.Reveal
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import com.aoitalk.mobile.*
import org.json.JSONObject
import java.time.Instant
import java.time.ZoneId
import java.time.format.DateTimeFormatter
import kotlin.math.roundToInt

internal data class ObservationEditor(val origin: Origin, val index: Int)

private val dateFormat = DateTimeFormatter.ofPattern("yyyy/M/d HH:mm")
private fun stamp(iso: String) = runCatching {
    Instant.parse(iso).atZone(ZoneId.systemDefault()).format(dateFormat)
}.getOrDefault("")

internal fun describe(change: JSONObject): String {
    val tag = when (change.opt("kind")) {
        "memory" -> categories[change.optString("category")]
        "emotion" -> emotions[change.optString("emotion")]
        "relationship" -> change.optString("target") + "への" + attitudes[change.optString("attitude")].orEmpty()
        "belief" -> basis[change.optString("basis")]
        "goal" -> if (change.opt("completed") == true) "達成済み" else "目標"
        "reflection" -> "内省"
        "development" -> traits[change.optString("trait_name")]
        else -> null
    }
    val delta = change.optInt("delta")
    val value = change.stringOrNull("text") ?: if (delta > 0) "+$delta" else delta.toString()
    return listOfNotNull(tag, value).joinToString("　")
}

@Composable
private fun Measures(data: JSONObject, names: Map<String, String>, default: Int = 0, signed: Boolean = false) {
    names.forEach { (key, label) ->
        val value = data.optDouble(key, default.toDouble()).roundToInt()
        Row(Modifier.fillMaxWidth().padding(vertical = 4.dp), verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            Text(label, Modifier.weight(1.5f), style = MaterialTheme.typography.bodyMedium)
            LinearProgressIndicator(progress = { if (signed) (100 + value) / 200f else value / 100f },
                modifier = Modifier.weight(1f))
            Text(value.toString(), style = MaterialTheme.typography.labelMedium)
        }
    }
}

@Composable
private fun SectionTitle(title: String) {
    Text(title, Modifier.fillMaxWidth().padding(top = 12.dp, bottom = 4.dp),
        style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.SemiBold)
}

@Composable
internal fun SubjectState(data: CharacterState, locked: Boolean, analyze: () -> Unit, source: (String) -> Unit) {
    val state = data.state ?: return
    var filter by remember { mutableStateOf("") }
    var notes by remember { mutableStateOf(false) }
    val memories = remember(state, filter) {
        state.getJSONArray("memories").objects().filter { it.optString("text").contains(filter.trim(), ignoreCase = true) }
    }
    val people = state.getJSONObject("relationships")
    val records = remember(state) {
        val goals = state.getJSONObject("goals")
        state.getJSONArray("beliefs").objects() + goals.keys().asSequence().map(goals::getJSONObject).toList() +
            state.getJSONArray("reflections").objects()
    }
    val last = data.origins.lastOrNull()
    LazyColumn(Modifier.fillMaxSize(), contentPadding = PaddingValues(bottom = 22.dp)) {
        item {
            OutlinedButton(analyze, enabled = !locked && data.policy.present &&
                last?.role == "assistant" && last.inspectable) {
                Text("最後の応答をローカルで分析")
            }
            if (!data.policy.present) Notice("この話者は不在です。在席に戻すまで分析しません。")
            if (data.status == "failed") Notice("前回の分析に失敗しました。利用できるローカルモデルを確認してください。")
            SectionTitle("短期の感情と長期の気分")
            Measures(state.getJSONObject("emotions"), emotions)
            Measures(state, mapOf("mood" to "気分"), signed = true)
            SectionTitle("人格と成長")
            Measures(state.getJSONObject("traits"), traits, default = 50)
        }
        items(state.getJSONArray("development").objects()) { row ->
            Text(describe(row.getJSONObject("change")))
        }
        item {
            SectionTitle("人物への感情")
            if (people.length() == 0) Notice("記録はありません。")
        }
        items(people.keys().asSequence().toList()) { name ->
            Text(name, style = MaterialTheme.typography.titleSmall)
            Measures(people.getJSONObject(name), attitudes, signed = true)
        }
        item {
            SectionTitle("記憶")
            TextFieldLine("記憶を絞り込む", filter, { filter = it })
            if (memories.isEmpty()) Notice("該当する記憶はありません。")
        }
        items(memories) { row ->
            val tags = listOfNotNull(categories[row.optString("category")],
                "重要度 " + row.optInt("importance"), "確信度 " + row.optInt("confidence"),
                "固定".takeIf { row.opt("pinned") == true },
                when {
                    row.opt("archived") == true -> "アーカイブ"
                    row.opt("recalled") == true -> "想起"
                    else -> null
                })
            Column(Modifier.padding(vertical = 8.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                Text(tags.joinToString(" ・ "), style = MaterialTheme.typography.labelMedium,
                    color = MaterialTheme.colorScheme.primary)
                Text(row.optString("text"))
                TextButton({ source(row.getJSONObject("source").text("message_id")) }, enabled = !locked) { Text("出典と訂正を開く") }
            }
            HorizontalDivider()
        }
        item {
            SectionTitle("信念・目標・内省")
            if (records.isEmpty()) Notice("記録はありません。")
        }
        items(records) { row ->
            ItemRow(describe(row.getJSONObject("change"))) {
                if (!locked) source(row.getJSONObject("source").text("message_id"))
            }
        }
        item {
            TextButton({ notes = !notes }) { Text(if (notes) "背景文を閉じる" else "会話で参照する背景文") }
            if (notes) Text(data.notes.ifBlank { "背景文はありません。" })
        }
    }
}

@Composable
internal fun Sources(
    data: CharacterState, locked: Boolean, focus: String?,
    edit: (ObservationEditor) -> Unit, confirm: (Change.Forget) -> Unit, save: (Change) -> Unit,
    onMessage: ((String, String) -> Unit)?,
) {
    val rows = remember(data) { data.origins.asReversed() }
    val list = rememberLazyListState()
    var expanded by remember(focus) { mutableStateOf(focus) }
    LaunchedEffect(focus) {
        val index = rows.indexOfFirst { it.id == focus }
        if (index >= 0) list.scrollToItem(index + 1)
    }
    LazyColumn(Modifier.fillMaxSize(), state = list, contentPadding = PaddingValues(bottom = 20.dp)) {
        item {
            Notice("訂正は新しい版に保存されます。忘却するとこの出典と関連する観察を応答から外し、元の発言は保持します。")
            if (rows.isEmpty()) Notice("有効化後に受け取った発言はありません。")
        }
        items(rows, key = { it.id }) { row ->
            val heading = (if (row.role == "assistant") "応答" else "発言") + "　" + stamp(row.time)
            val tag = listOfNotNull("第" + row.versions + "版", "固定".takeIf { row.pinned },
                when {
                    row.forgotten -> "忘却済み"
                    !row.visible -> "出典の変更により非表示"
                    else -> null
                }).joinToString(" ・ ")
            ItemRow(heading, tag, if (expanded == row.id) "閉じる" else "詳細を表示") {
                expanded = if (row.id == expanded) null else row.id
            }
            Reveal(expanded == row.id) {
                Column(Modifier.fillMaxWidth().padding(vertical = 6.dp),
                    verticalArrangement = Arrangement.spacedBy(6.dp)) {
                    if (row.inspectable) {
                        if (row.changes.isEmpty()) Notice("観察内容はありません。")
                        row.changes.forEachIndexed { index, change ->
                            Text(describe(change))
                            Buttons {
                                if (change.stringOrNull("text") != null) {
                                    TextButton({ edit(ObservationEditor(row, index)) }, enabled = !locked && row.editable) { Text("編集") }
                                }
                                if (change.opt("kind") == "goal") {
                                    TextButton({ save(Change.Replace(row, row.toggleGoal(index))) }, enabled = !locked && row.editable) {
                                        Text(if (change.opt("completed") == true) "目標を再開" else "目標を達成")
                                    }
                                }
                            }
                        }
                        Buttons {
                            TextButton({ edit(ObservationEditor(row, row.changes.size)) },
                                enabled = !locked && row.changes.size < 64) { Text("記憶を追加") }
                            TextButton({ save(Change.Pin(row)) }, enabled = !locked) {
                                Text(if (row.pinned) "固定を解除" else "記憶を固定")
                            }
                        }
                    }
                    Buttons {
                        if (onMessage != null) TextButton({ onMessage(data.session, row.id) }, enabled = !locked) { Text("会話を開く") }
                        if (row.inspectable || row.forgotten) {
                            OutlinedButton({ confirm(Change.Forget(row)) }, enabled = !locked) {
                                Text(if (row.forgotten) "復元" else "この出典を忘れる")
                            }
                        }
                    }
                    HorizontalDivider()
                }
            }
        }
    }
}
