package com.aoitalk.mobile.chat

import androidx.activity.compose.BackHandler
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.input.key.*
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.input.TextFieldValue
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.aoitalk.mobile.MobileClient
import kotlinx.coroutines.delay

internal class MentionPicker(
    val trigger: MentionTrigger?, val members: Boolean, val title: String?,
    val rows: List<String>, val status: String?, val highlight: Int,
    val move: (Int) -> Unit, val choose: (Int) -> Unit,
    val back: () -> Unit, val close: () -> Unit,
) {
    fun key(event: KeyEvent): Boolean {
        if (trigger == null) return false
        when (event.key) {
            Key.Escape -> back()
            Key.DirectionDown, Key.DirectionUp -> {
                if (members) return false
                if (rows.isNotEmpty()) move((highlight + rows.size + if (event.key == Key.DirectionDown) 1 else -1) % rows.size)
            }
            Key.Tab, Key.Enter, Key.NumPadEnter -> {
                if (members) return false
                if (event.nativeKeyEvent.repeatCount == 0 && highlight in rows.indices) choose(highlight)
            }
            else -> return false
        }
        return true
    }
}

@Composable
internal fun rememberMentionPicker(
    client: MobileClient?, input: TextFieldValue, project: String?, session: String?, online: Boolean,
    enabled: Boolean, dismiss: () -> Unit, memberStart: Int? = null, hasMembers: Boolean = false,
    completeCommand: ((String) -> Unit)? = null,
    accept: (MentionTrigger, ComposerMention) -> Unit,
): MentionPicker {
    val end = input.selection.end
    val prefix = if (completeCommand != null) detectSlashPrefix(input.text, end) else null
    val hints = referenceCommands.keys.filter { prefix != null && it.startsWith(prefix, true) }
    val trigger = when {
        !enabled || !input.selection.collapsed || isMaskingText(input.text) -> null
        hints.isNotEmpty() -> MentionTrigger("", 0, end)
        memberStart != null -> MentionTrigger(input.text.substring(memberStart + 1, end), memberStart, end)
        else -> detectMentionTrigger(input.text, end) ?: slashReference(input.text, end)
    }
    val anchor = trigger?.let { input.text.take(it.start + 1) }
    var kind by remember(client, project, session, anchor, trigger?.kind) { mutableStateOf(trigger?.kind) }
    var people by remember(session, anchor) { mutableStateOf<Boolean?>(null) }
    val query = trigger?.query.orEmpty()
    val members = hasMembers && trigger != null && kind == null && (people ?: (memberStart != null && query.isNotEmpty()))
    val selected = kind
    val access = client?.permissionRevision?.collectAsStateWithLifecycle()?.value
    val needsName = query.isEmpty() && (selected == MentionKind.FILE || selected == MentionKind.DOCS)
    var result by remember(client, project, session, access, online, trigger, selected) { mutableStateOf<MentionSearchResult?>(null) }
    LaunchedEffect(client, project, session, access, online, trigger, selected) {
        if (trigger != null && selected != null && client != null && online && !needsName) {
            if (query.isNotEmpty()) delay(140)
            result = searchMentions(client, selected, query, project, session)
        }
    }
    val types = MentionKind.entries.filter { client != null && (it != MentionKind.FILE || !project.isNullOrBlank() || client.userId.isNotBlank()) }
    val memberOption = hasMembers && memberStart != null
    val items = result?.items.orEmpty()
    val rows = when {
        trigger == null || members -> emptyList()
        hints.isNotEmpty() -> hints.map { "$it　${referenceCommands[it]?.label}" }
        selected != null -> items.map { it.name }
        else -> buildList {
            if (memberOption) add("担当")
            addAll(types.map { it.label })
        }
    }
    var highlight by remember(trigger, selected, members, rows) { mutableIntStateOf(0) }
    val status = when {
        selected == null || items.isNotEmpty() -> null
        !online -> "オフライン"
        needsName -> "${selected.label}を検索…"
        result == null -> "候補を検索中…"
        result?.failed == true -> "候補を取得できませんでした。"
        else -> "一致する候補がありません。"
    }
    return MentionPicker(trigger, members, if (members) "担当" else selected?.label, rows, status, highlight,
        move = { highlight = it }, choose = { index ->
            when {
                selected != null && trigger != null -> accept(trigger, items[index])
                hints.isNotEmpty() -> completeCommand?.invoke(hints[index])
                memberOption && index == 0 -> people = true
                else -> kind = types[index - (rows.size - types.size)]
            }
        }, back = {
            if (selected != null || members) { kind = null; people = false } else dismiss()
        }, close = dismiss)
}

@Composable
internal fun MentionSuggestList(picker: MentionPicker) {
    if (picker.trigger == null) return
    BackHandler { picker.back() }
    val colors = MaterialTheme.colorScheme
    Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
        if (picker.title != null) IconButton(picker.back, Modifier.semantics { contentDescription = "種類に戻る" }) { ChatGlyph("back") }
        Text(picker.title ?: "参照の種類", Modifier.weight(1f).padding(horizontal = 12.dp), style = MaterialTheme.typography.labelLarge)
        TextButton(picker.close) { Text("取消") }
    }
    if (picker.members) return
    val list = rememberLazyListState()
    LaunchedEffect(picker.highlight, picker.rows) {
        if (picker.rows.isNotEmpty()) list.scrollToItem(picker.highlight)
    }
    LazyColumn(Modifier.fillMaxWidth().heightIn(max = 144.dp), state = list) {
        picker.status?.let { item { Note(it, Modifier.padding(12.dp)) } }
        items(picker.rows.size) { index ->
            Row(Modifier.fillMaxWidth().background(if (index == picker.highlight) colors.secondaryContainer else colors.surface)
                .clickable { picker.choose(index) }.heightIn(min = 48.dp).padding(horizontal = 12.dp),
                verticalAlignment = Alignment.CenterVertically) {
                Text(picker.rows[index], Modifier.weight(1f), maxLines = 1, overflow = TextOverflow.Ellipsis, style = MaterialTheme.typography.bodyMedium)
                if (picker.title == null) Text("›", color = colors.primary)
            }
        }
    }
    HorizontalDivider(color = colors.outlineVariant)
}
