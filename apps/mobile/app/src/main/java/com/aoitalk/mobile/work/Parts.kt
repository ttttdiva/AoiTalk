package com.aoitalk.mobile.work

import androidx.compose.foundation.layout.*
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.aoitalk.mobile.*
import com.aoitalk.mobile.chat.Notice
import java.util.UUID

@Composable
internal fun RefChip(ref: Ref, onClick: () -> Unit) {
    AssistChip(onClick = onClick, label = {
        Text(ref.label, maxLines = 2, overflow = TextOverflow.Ellipsis)
    })
}

internal fun statusLabel(status: String, asks: Int = 1) = when (status) {
    "running" -> "動いている"
    "queued" -> "待ち"
    "ready" -> "準備中"
    "waiting" -> "空き待ち"
    "resting" -> "休み"
    "blocked" -> if (asks > 0) "返事待ち" else "止まっている"
    "done" -> "完了"
    "failed" -> "失敗"
    "stopped", "cancelled" -> "止めた"
    else -> "不明"
}

@Composable
internal fun Status(status: String, asks: Int = 1) {
    val colors = MaterialTheme.aoiColors
    val color = when (status) {
        "failed" -> colors.danger
        "blocked", "waiting" -> colors.warning
        "done" -> colors.success
        "running" -> colors.info
        else -> MaterialTheme.colorScheme.onSurfaceVariant
    }
    val large = androidx.compose.ui.platform.LocalDensity.current.fontScale > 1.4f
    Text(if (large && status == "running") "進行中" else statusLabel(status, asks), color = color,
        style = if (large) MaterialTheme.typography.labelSmall else MaterialTheme.typography.labelLarge)
}

@Composable
internal fun MadePreview(store: WorkStore, made: Made, close: () -> Unit, open: (String) -> Unit) {
    var point by remember(made.id) { mutableStateOf<Pair<Ref, String>?>(null) }
    Side(store, SideTarget(made = made), close, { ref, prefix -> point = ref to prefix }, open)
    point?.let { (ref, prefix) ->
        PointSheet(ref, prefix, { point = null }) { text ->
            val sent = store.send(made.chatId, ChatSay(text, UUID.randomUUID().toString(), refs = listOf(ref)))
            if (sent) {
                close()
                open("work/${made.chatId}")
            }
            sent
        }
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
private fun PointSheet(ref: Ref, prefix: String, close: () -> Unit, submit: (String) -> Boolean) {
    var text by remember(ref, prefix) { mutableStateOf(prefix) }
    var error by remember(ref) { mutableStateOf(false) }
    var sent by remember(ref) { mutableStateOf(false) }
    ModalBottomSheet(onDismissRequest = close, sheetState = rememberModalBottomSheetState(skipPartiallyExpanded = true)) {
        Column(Modifier.fillMaxWidth().imePadding().verticalScroll(rememberScrollState()).padding(16.dp),
            verticalArrangement = Arrangement.spacedBy(10.dp)) {
            Text(ref.label, style = MaterialTheme.typography.titleMedium)
            ref.quote?.let { Text("指した時の内容\n$it", maxLines = 4, overflow = TextOverflow.Ellipsis) }
            OutlinedTextField(text, { if (it.length <= 100_000) text = it }, Modifier.fillMaxWidth(),
                label = { Text("伝えたいこと") }, maxLines = 5)
            if (error) Text("送信箱を確認できません。", color = MaterialTheme.colorScheme.error)
            Button({
                if (!sent) {
                    sent = submit(text)
                    if (sent) close() else error = true
                }
            }, enabled = text.isNotBlank() && !sent) { Text("送る") }
        }
    }
}

@Composable
internal fun WorkNotice(store: WorkStore, inRoom: Boolean = false) {
    val state by store.state.collectAsStateWithLifecycle()
    val online by store.online.collectAsStateWithLifecycle()
    if (!inRoom && state.loading && state.list == null) LinearProgressIndicator(Modifier.fillMaxWidth())
    OfflineHint(!online)
    Notice((if (inRoom) state.roomError else state.error)?.let(::safeNotice), store::refresh)
}
