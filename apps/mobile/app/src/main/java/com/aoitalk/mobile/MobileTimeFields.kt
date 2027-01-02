package com.aoitalk.mobile

import androidx.activity.compose.BackHandler
import androidx.compose.foundation.layout.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import org.json.JSONObject
import java.time.Duration
import java.time.Instant
import java.time.temporal.ChronoUnit

@Composable
internal fun MobileTimeFields(
    entry: JSONObject?, busy: Boolean, enabled: Boolean, close: () -> Unit,
    save: (JSONObject) -> Unit, remove: (() -> Unit)? = null, changedState: ((Boolean) -> Unit)? = null,
) {
    val id = entry?.stringOrNull("id")
    val running = entry != null && entry.isNull("ended_at")
    val until = rememberSaveable(id) { Instant.now().truncatedTo(ChronoUnit.MINUTES).toString() }
    val initialStart = timerInput(if (entry == null) Instant.parse(until).minusSeconds(3600) else timerInstant(entry.stringOrNull("started_at")))
    val initialEnd = timerInput(if (entry == null) Instant.parse(until) else timerInstant(entry.stringOrNull("ended_at")))
    var from by rememberSaveable(id) { mutableStateOf(initialStart) }
    var to by rememberSaveable(id) { mutableStateOf(initialEnd) }
    var note by rememberSaveable(id) { mutableStateOf(entry?.stringOrNull("note").orEmpty()) }
    var discard by remember(id) { mutableStateOf(false) }
    val changed = from != initialStart || to != initialEnd || note != entry?.stringOrNull("note").orEmpty()
    SideEffect { changedState?.invoke(changed) }
    val values = remember(entry, from, to, note) { runCatching { timerChanges(entry, from, to, note) }.getOrNull() }
    val start = timerInstant(from)
    val end = timerInstant(to)
    fun back() {
        if (!busy) {
            if (changed) discard = true else close()
        }
    }
    BackHandler { back() }
    if (discard) Confirm("入力中の時間記録を破棄しますか？", "破棄", { discard = false }, close)
    TextFieldLine("開始　YYYY-MM-DD HH:mm", from, { from = it }, enabled = !busy)
    if (!running) {
        TextFieldLine("終了　YYYY-MM-DD HH:mm", to, { to = it }, enabled = !busy)
        Row(horizontalArrangement = Arrangement.spacedBy(4.dp)) {
            for (minutes in listOf(15L, 30L, 60L)) {
                TextButton({ to = timerInput(start?.plusSeconds(minutes * 60)) },
                    enabled = !busy && start != null, contentPadding = PaddingValues(horizontal = 8.dp)) {
                    Text("＋${minutes}分")
                }
            }
            if (start != null && end != null && start < end) Text(
                workDuration(Duration.between(start, end).seconds), Modifier.padding(top = 12.dp),
                style = MaterialTheme.typography.labelMedium, color = MaterialTheme.colorScheme.primary,
            )
        }
    } else {
        Text("計測中", color = MaterialTheme.colorScheme.primary)
    }
    TextFieldLine("作業メモ", note, { note = it }, lines = 2, enabled = !busy)
    if (values == null) Notice("日時と開始・終了の順序を確認してください。")
    Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
        if (remove != null) TextButton(remove, enabled = !busy && enabled) { Text("削除", color = MaterialTheme.colorScheme.error) }
        Spacer(Modifier.weight(1f))
        TextButton(::back, enabled = !busy) { Text("取消") }
        Button({ values?.let(save) }, enabled = enabled && !busy && values != null && (entry == null || changed)) { Text("保存") }
    }
}
