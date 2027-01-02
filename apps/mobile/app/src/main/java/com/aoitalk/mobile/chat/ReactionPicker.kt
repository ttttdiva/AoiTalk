package com.aoitalk.mobile.chat

import android.icu.lang.UCharacter
import android.icu.lang.UProperty
import android.icu.text.BreakIterator
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.grid.GridCells
import androidx.compose.foundation.lazy.grid.LazyVerticalGrid
import androidx.compose.foundation.lazy.grid.items
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp

private val frequent = listOf("👍", "❤️", "😂", "🎉", "🙏", "👏", "🔥", "👀", "✅", "✨", "😊", "💯")
private val categories = mapOf(
    "表情" to "😀:笑顔 😄:にこにこ 😁:にやり 😂:笑い涙 🤣:爆笑 😊:笑顔照れ 😅:冷や汗 😍:大好き 🥰:幸せ 😘:キス 😎:かっこいい 🤩:感動 🥳:お祝い 😋:おいしい 🤔:考える疑問 🫡:敬礼了解 🤫:内緒 😮:驚き 😱:びっくり 😭:泣く悲しい 🥹:感涙 🥺:お願い 😢:涙 😴:眠い 😇:天使 😡:怒り 🤯:衝撃 🫠:溶ける 🤗:ハグ",
    "手・人" to "👍:いいね賛成good 👎:反対 👏:拍手 🙌:万歳 🙏:お願いありがとう感謝 🤝:握手同意 👌:了解ok ✌️:ピース 👋:挨拶またね 💪:頑張れ 🤞:祈り 🫶:ハート 👊:拳 🤟:愛 👀:目見る確認 🙆:賛成 🙅:だめ 🙇:お辞儀感謝",
    "ハート・記号" to "❤️:赤ハート好きlove 🧡:橙ハート 💛:黄ハート 💚:緑ハート 💙:青ハート 💜:紫ハート 🖤:黒ハート 🤍:白ハート 💔:失恋 💕:ハート 💯:満点 ✅:完了確認チェックok ❌:だめバツ ❓:疑問質問 ❗:感嘆注意 ⭕:丸正解 ⚠️:注意 🔍:検索 💡:アイデア 💤:眠い",
    "動物・自然" to "🐶:犬いぬ 🐱:猫ねこ 🐰:うさぎ 🐻:くま 🐼:パンダ 🦊:きつね 🐧:ペンギン 🐣:ひよこ 🐸:かえる 🐈:猫 🐕:犬 🌸:桜花 🌹:バラ 🌱:芽 🍀:幸運 🌈:虹 ☀️:晴れ太陽 🌙:月 ⭐:星 ✨:きらきら星 🔥:炎火 ❄️:雪",
    "食べ物" to "🍙:おにぎり 🍣:寿司 🍜:ラーメン 🍕:ピザ 🍔:ハンバーガー 🍎:りんご 🍓:いちご 🍰:ケーキ 🍫:チョコ 🍮:プリン 🍩:ドーナツ ☕:コーヒー休憩 🍵:お茶 🍻:乾杯ビール",
    "お祝い・道具" to "🎉:おめでとうお祝い 🎊:くす玉祝い 🎂:誕生日ケーキ 🎁:プレゼント 🏆:優勝 🥇:金メダル 🚀:ロケット出発 🎵:音楽 🎮:ゲーム 📣:応援 📌:ピン 📝:メモ 📷:写真 💻:パソコン 🛠️:修正作業 🕒:時間 🔔:通知",
).mapValues { (_, entries) -> entries.split(' ') }

// One grapheme can contain multiple code points (flags, skin tones, family sequences and keycaps).
private fun isEmoji(text: String): Boolean {
    if (text.isEmpty()) return false
    val first = text.codePointAt(0)
    if (!UCharacter.hasBinaryProperty(first, UProperty.EMOJI)) return false
    if (text.first() in "0123456789#*" && !text.endsWith('\u20e3')) return false
    val boundaries = BreakIterator.getCharacterInstance()
    boundaries.setText(text)
    return boundaries.next() == text.length
}

@Composable
private fun EmojiCell(emoji: String, label: String = emoji, choose: () -> Unit) {
    Box(Modifier.size(48.dp).semantics { contentDescription = label }.clickable(onClick = choose),
        contentAlignment = Alignment.Center) {
        Text(emoji, fontSize = 23.sp, maxLines = 1)
    }
}

@Composable
internal fun QuickReactions(choose: (String) -> Unit, more: () -> Unit) {
    Row(Modifier.padding(horizontal = 4.dp)) {
        frequent.take(5).forEach { emoji -> EmojiCell(emoji) { choose(emoji) } }
        EmojiCell("＋", "絵文字を選ぶ", more)
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
internal fun ReactionPicker(choose: (String) -> Unit, close: () -> Unit) {
    var query by remember { mutableStateOf("") }
    var category by remember { mutableStateOf("よく使う") }
    val search = query.trim()
    val direct = remember(search) { isEmoji(search) }
    val matches = remember(search, category) {
        when {
            direct -> listOf(search)
            search.isNotEmpty() -> categories.flatMap { (name, entries) ->
                entries.filter { name.contains(search) || it.contains(search, ignoreCase = true) }
            }.map { it.substringBefore(':') }
            category == "よく使う" -> frequent
            else -> categories.getValue(category).map { it.substringBefore(':') }
        }
    }
    ModalBottomSheet(onDismissRequest = close, sheetState = rememberModalBottomSheetState(skipPartiallyExpanded = true)) {
        Column(Modifier.fillMaxWidth().imePadding().padding(bottom = 12.dp)) {
            OutlinedTextField(query, { query = it }, Modifier.fillMaxWidth().padding(horizontal = 16.dp),
                label = { Text("検索または絵文字を入力") }, singleLine = true,
                keyboardOptions = KeyboardOptions(imeAction = ImeAction.Done),
                keyboardActions = KeyboardActions(onDone = { if (direct) choose(search) else defaultKeyboardAction(ImeAction.Done) }))
            if (search.isEmpty()) HorizontalChoices {
                (listOf("よく使う") + categories.keys).forEach { name ->
                    FilterChip(category == name, { category = name }, { Text(name) })
                }
            }
            if (matches.isEmpty()) Note("該当する絵文字がありません", Modifier.padding(16.dp))
            else key(category, search) {
                LazyVerticalGrid(GridCells.Adaptive(48.dp), Modifier.fillMaxWidth().heightIn(max = 320.dp),
                    contentPadding = PaddingValues(horizontal = 12.dp, vertical = 8.dp)) {
                    items(matches) { emoji -> EmojiCell(emoji) { choose(emoji) } }
                }
            }
        }
    }
}
