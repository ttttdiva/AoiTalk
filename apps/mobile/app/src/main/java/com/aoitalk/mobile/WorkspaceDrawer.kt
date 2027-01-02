package com.aoitalk.mobile

import androidx.compose.foundation.Canvas
import androidx.compose.foundation.clickable
import androidx.compose.foundation.combinedClickable
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.aoitalk.mobile.chat.ChatMode
import com.aoitalk.mobile.chat.Ask
import com.aoitalk.mobile.chat.Panel
import com.aoitalk.mobile.chat.Rename
import com.aoitalk.mobile.chat.SearchMatch
import com.aoitalk.mobile.chat.copy
import com.aoitalk.mobile.chat.localChat
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.delay
import org.json.JSONObject

private val drawerFilters = linkedMapOf(
    "all" to "すべて", "ready" to "完了", "needs_attention" to "要確認", "working" to "実行中",
)

@Composable
internal fun WorkspaceDrawer(
    client: MobileClient, visible: Boolean, open: (String) -> Unit, searchRequest: Int = 0,
) {
    // Only conversation things live here: new chat, new group, search,
    // filter, settings, and the list. Other screens are in Settings.
    var search by remember(client) { mutableStateOf(false) }
    var term by remember(client) { mutableStateOf("") }
    var grouped by remember(client) { mutableStateOf(false) }
    var filter by remember(client) { mutableStateOf("all") }
    var filtering by remember(client) { mutableStateOf(false) }
    var expanded by remember(client) { mutableStateOf<String?>(null) }
    val model = localChat.current
    val archive = model.chat.archive
    val index by archive.index.collectAsStateWithLifecycle()
    val room by model.chat.room.collectAsStateWithLifecycle()
    val project by client.projectId.collectAsStateWithLifecycle()
    val online by client.online.collectAsStateWithLifecycle()
    val screens = LocalFilesState.current
    fun setSearch(value: Boolean) {
        search = value
        if (!value) { term = ""; archive.refresh("") }
    }
    fun roomPage(session: String?, page: String) {
        if (session != null) model.chat.open(session)
        screens?.roomRequest = session to page
        open("chat")
    }
    LaunchedEffect(searchRequest) { if (searchRequest > 0) search = true }
    LaunchedEffect(visible) { if (!visible) { expanded = null; if (search) setSearch(false) } }
    LaunchedEffect(search, term) { if (search) archive.refresh(term) }
    val searching = search && term.isNotBlank()
    val characterMode = index.mode == ChatMode.CHARACTER
    val narrowed = filter != "all" || (!characterMode && (grouped || project != null))
    val rows = remember(index.threads, index.characters, index.mode, index.matches, project, searching, grouped, filter) {
        // The list holds only the current chat mode's conversations (the Web mode query).
        val data = if (searching) index.matches.orEmpty()
            else index.visibleThreads
                // Unsent/legacy empty drafts are not conversations yet.
                .filterNot { it.local && it.count == 0 && it.title.isBlank() }
                .map { SearchMatch.from(it) }
        data.filter {
            (characterMode || project == null || it.projectId == project) &&
                (filter == "all" || filter == it.status)
        }.groupBy { if (grouped && !characterMode) it.projectId else null }
    }
    LaunchedEffect(visible, index.ready) {
        if (visible && index.ready && index.threads.isEmpty() && !index.busy && index.query.isBlank()) archive.refresh()
    }
    val pull = rememberPullState()
    // The spinner follows the archive reload the pull started.
    LaunchedEffect(index.busy) { pull.loadBusy(index.busy) }
    Column(Modifier.fillMaxSize().padding(horizontal = 10.dp)) {
        Row(Modifier.fillMaxWidth().heightIn(min = 56.dp), verticalAlignment = Alignment.CenterVertically) {
            IconButton({ model.chat.ensureDraft(forceNew = true); open("chat") },
                Modifier.semantics { contentDescription = "新しい会話" }) { Mark("plus") }
            if (online) IconButton({ roomPage(null, "group") },
                Modifier.semantics { contentDescription = "グループを作成" }) { Mark("group") }
            Spacer(Modifier.weight(1f))
            IconButton({ setSearch(!search) }, Modifier.semantics {
                contentDescription = if (search) "検索を閉じる" else "会話を検索"
            }) { Mark("search") }
            IconButton({ filtering = !filtering }, Modifier.semantics {
                contentDescription = if (narrowed) "絞り込み（適用中）" else "絞り込み"
            }) {
                CompositionLocalProvider(LocalContentColor provides
                    if (narrowed || filtering) MaterialTheme.colorScheme.primary else LocalContentColor.current) { Mark("filter") }
            }
            IconButton({ open("settings") }, Modifier.semantics { contentDescription = "設定" }) { Mark("settings") }
        }
        SingleChoiceSegmentedButtonRow(Modifier.fillMaxWidth()) {
            ChatMode.entries.forEachIndexed { i, mode ->
                SegmentedButton(
                    selected = index.mode == mode,
                    enabled = index.ready && room?.canSwitchMode != false,
                    onClick = { model.chat.switchMode(mode) },
                    shape = SegmentedButtonDefaults.itemShape(i, ChatMode.entries.size),
                ) { Text(mode.label, maxLines = 1, overflow = TextOverflow.Ellipsis) }
            }
        }
        Reveal(search) {
            OutlinedTextField(term, { term = it }, Modifier.fillMaxWidth(), singleLine = true,
                label = { Text(index.mode.label + "の会話を検索") })
        }
        Reveal(filtering) { Column(Modifier.fillMaxWidth().padding(vertical = 6.dp),
            verticalArrangement = Arrangement.spacedBy(6.dp)) {
            Row(Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()),
                horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                drawerFilters.forEach { (id, label) ->
                    FilterChip(filter == id, { filter = id }, label = { Text(label, fontSize = 12.sp) })
                }
            }
            if (!characterMode) WorkspaceScopeBar(client)
            if (!characterMode) Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                FilterChip(!grouped, { grouped = false }, label = { Text("時系列", fontSize = 12.sp) })
                FilterChip(grouped, { grouped = true }, label = { Text("プロジェクト別", fontSize = 12.sp) })
            }
            HorizontalDivider()
        } }
        if (index.busy) LinearProgressIndicator(Modifier.fillMaxWidth())
        PullRefresh(pull, onRefresh = {
            // Explicit pull: bypass the automatic-refresh coalescing.
            if (index.ready && pull.start(index.busy)) {
                archive.refresh(if (searching) term else "", force = true)
            }
        }, modifier = Modifier.weight(1f)) {
        LazyColumn(Modifier.fillMaxSize()) {
            rows.forEach { (id, matches) ->
                if (grouped && matches.isNotEmpty()) item {
                    Text(index.projects[id] ?: "プロジェクトなし", fontSize = 12.sp, modifier = Modifier.padding(8.dp))
                }
                items(matches, key = { it.sessionId + ":" + it.messageId.orEmpty() }) { row ->
                    Column {
                        DrawerThread(row, {
                            expanded = null
                            model.chat.open(row.sessionId, row.messageId); open("chat")
                        }, { expanded = if (expanded == row.sessionId) null else row.sessionId })
                        Reveal(expanded == row.sessionId) {
                            DrawerActions(row, online, { expanded = null }, open = open, roomPage = ::roomPage)
                        }
                    }
                }
            }
            if (rows.values.all { it.isEmpty() } && !index.busy && index.ready) item {
                Text(when {
                    searching || narrowed -> "条件に一致する会話がありません。"
                    characterMode -> "キャラクターとの会話はまだありません"
                    else -> "会話はまだありません"
                },
                    Modifier.padding(12.dp), fontSize = 13.sp,
                    color = MaterialTheme.colorScheme.onSurfaceVariant)
            }
        }
        }
    }
}

/** Long-press actions, opened right under the conversation instead of a popup. */
@OptIn(ExperimentalLayoutApi::class)
@Composable
internal fun DrawerActions(
    target: SearchMatch, online: Boolean, done: () -> Unit, open: (String) -> Unit,
    roomPage: (String?, String) -> Unit,
) {
    val context = LocalContext.current
    val model = localChat.current
    val archive = model.chat.archive
    var step by remember(target.sessionId) { mutableStateOf("") }
    var name by remember(target.sessionId) { mutableStateOf(target.title) }
    Surface(Modifier.fillMaxWidth().padding(start = 8.dp, end = 4.dp, bottom = 6.dp),
        color = MaterialTheme.colorScheme.surfaceVariant, shape = MaterialTheme.shapes.medium) {
        Column(Modifier.padding(8.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
            when (step) {
                "rename" -> {
                    OutlinedTextField(name, { name = it }, Modifier.fillMaxWidth(), singleLine = true,
                        label = { Text("会話名") }, isError = name.length > 180)
                    Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.End) {
                        TextButton({ step = "" }) { Text("やめる") }
                        TextButton({
                            archive.edit(target.sessionId, JSONObject().put("title", name.trim())); done()
                        }, enabled = name.isNotBlank() && name.length <= 180) { Text("保存") }
                    }
                }
                "upload" -> {
                    Text("会話の本文をこのアカウントのサーバーに送信します。保存済みの応答を再生成することはありません。",
                        fontSize = 13.sp)
                    Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.End) {
                        TextButton({ step = "" }) { Text("やめる") }
                        TextButton({ archive.upload(target.sessionId); done() }) { Text("同期") }
                    }
                }
                "delete" -> {
                    Text("この会話を削除します。元に戻せません。", fontSize = 13.sp)
                    Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.End) {
                        TextButton({ step = "" }) { Text("やめる") }
                        TextButton({
                            val current = model.chat.room.value
                            archive.delete(target.sessionId)
                            if (current?.thread?.id == target.sessionId) model.chat.ensureDraft(forceNew = true)
                            done()
                        }) { Text("削除", color = MaterialTheme.colorScheme.error) }
                    }
                }
                else -> FlowRow(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(2.dp)) {
                    TextButton({ step = "rename" }) { Text("名前を編集") }
                    TextButton({ archive.edit(target.sessionId, JSONObject().put("is_pinned", !target.pinned)); done() }) {
                        Text(if (target.pinned) "固定を解除" else "上に固定")
                    }
                    TextButton({ archive.fork(target.sessionId); done(); open("chat") }) { Text("会話全体を分岐") }
                    TextButton({ copy(context, target.sessionId); done() }) { Text("会話 ID をコピー") }
                    if (target.local) {
                        TextButton({ step = "upload" }) { Text("端末の履歴を同期") }
                        TextButton({ done(); roomPage(target.sessionId, "direct") }) { Text("直接接続を設定") }
                    } else if (online) {
                        TextButton({ done(); roomPage(target.sessionId, "context") }) { Text("会話の文脈") }
                    }
                    TextButton({ step = "delete" }) { Text("会話を削除", color = MaterialTheme.colorScheme.error) }
                }
            }
        }
    }
}

@Composable
private fun DrawerThread(row: SearchMatch, open: () -> Unit, longPress: (() -> Unit)?) {
    Row(Modifier.fillMaxWidth().combinedClickable(
        enabled = !row.unavailable, onLongClickLabel = "会話の操作", onLongClick = longPress, onClick = open,
    ).padding(horizontal = 12.dp, vertical = 10.dp),
        verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(10.dp)) {
        DrawerStatus(row.status)
        Column(Modifier.weight(1f)) {
            Text(row.title, fontSize = 14.sp, maxLines = 2, overflow = TextOverflow.Ellipsis,
                fontWeight = if (row.unread) FontWeight.Bold else FontWeight.Normal)
            if (row.excerpt.isNotBlank()) Text(row.excerpt, fontSize = 12.sp, maxLines = 1,
                overflow = TextOverflow.Ellipsis, color = MaterialTheme.colorScheme.onSurfaceVariant)
        }
        if (row.pinned) Text("固定", fontSize = 11.sp, color = MaterialTheme.colorScheme.primary)
    }
}

@Composable
private fun DrawerStatus(status: String) {
    val tint = when (status) {
        "ready" -> MaterialTheme.aoiColors.success
        "needs_attention" -> MaterialTheme.colorScheme.error
        else -> MaterialTheme.colorScheme.primary
    }
    Canvas(Modifier.size(18.dp).semantics {
        contentDescription = drawerFilters[status] ?: "会話"
    }) {
        val u = size.width / 22
        val stroke = androidx.compose.ui.graphics.drawscope.Stroke(2 * u)
        drawCircle(tint, 9 * u, style = stroke)
        when (status) {
            "ready" -> {
                drawLine(tint, Offset(6 * u, 11 * u), Offset(10 * u, 15 * u), 2 * u)
                drawLine(tint, Offset(10 * u, 15 * u), Offset(16 * u, 7 * u), 2 * u)
            }
            "needs_attention" -> {
                drawLine(tint, Offset(11 * u, 6 * u), Offset(11 * u, 13 * u), 2 * u)
                drawCircle(tint, 1.2f * u, Offset(11 * u, 16 * u))
            }
            "working" -> {
                drawLine(tint, center, Offset(11 * u, 5 * u), 2 * u)
                drawLine(tint, center, Offset(15 * u, 14 * u), 2 * u)
            }
        }
    }
}

@Composable
internal fun WorkspaceMemo(client: MobileClient, visible: Boolean, close: () -> Unit) {
    var text by remember(client) { mutableStateOf("") }
    var saved by remember(client) { mutableStateOf<String?>(null) }
    var error by remember(client) { mutableStateOf(false) }
    var retry by remember(client) { mutableIntStateOf(0) }
    val latest by rememberUpdatedState(text)
    val path = "/api/explorer/memo"
    // Keep the writer alive when the drawer closes. Edits are serialised and
    // never flushed into a different authenticated client.
    LaunchedEffect(client, visible, retry) {
        if (!visible || (saved != null && text != saved)) return@LaunchedEffect
        try {
            val before = text
            val response = client.get(path).obj()
            check(response.optBoolean("success"))
            if (text == before) {
                text = response.getString("content")
                saved = text
                error = false
            }
        } catch (cancel: CancellationException) { throw cancel }
        catch (_: Exception) { error = true }
    }
    LaunchedEffect(client, retry) {
        snapshotFlow { latest }.collect { value ->
            if (saved == null || value == saved) return@collect
            delay(900)
            if (value != latest) return@collect
            try {
                check(client.send("PUT", path, JSONObject().put("content",value)).obj().optBoolean("success"))
                saved = value
                error = false
            } catch (cancel: CancellationException) { throw cancel }
            catch (_: Exception) { error = true }
        }
    }
    if (!visible) return
    Panel("一時メモ", close) {
        OutlinedTextField(text, { text = it }, Modifier.fillMaxWidth().heightIn(min = 320.dp),
            enabled = saved != null, label = { Text("一時メモの本文") })
        if (error) TextButton({ retry++ }) { Text("同期できません。再試行") }
        else Text(if (saved == null) "読み込み中…" else if (text == saved) "保存済み" else "保存中…")
    }
}
