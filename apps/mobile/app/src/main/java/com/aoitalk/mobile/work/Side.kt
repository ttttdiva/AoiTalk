package com.aoitalk.mobile.work

import androidx.compose.foundation.*
import androidx.compose.foundation.gestures.detectDragGestures
import androidx.compose.foundation.gestures.detectTransformGestures
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.*
import androidx.compose.foundation.pager.HorizontalPager
import androidx.compose.foundation.pager.rememberPagerState
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clipToBounds
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Rect
import androidx.compose.ui.graphics.ImageBitmap
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.hapticfeedback.HapticFeedbackType
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.platform.LocalHapticFeedback
import androidx.compose.ui.platform.LocalUriHandler
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.SpanStyle
import androidx.compose.ui.text.buildAnnotatedString
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.text.withStyle
import androidx.compose.ui.unit.dp
import androidx.compose.ui.window.Dialog
import androidx.compose.ui.window.DialogProperties
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.aoitalk.mobile.*
import com.aoitalk.mobile.chat.Note
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject

internal data class SideTarget(val ref: Ref? = null, val made: Made? = null, val id: String? = made?.id ?: ref?.madeId)

@Composable
internal fun OpenLink(url: String, open: (String) -> Unit) {
    val handler = LocalUriHandler.current
    var failed by remember(url) { mutableStateOf(false) }
    if (url.startsWith("/#/operations")) TextButton({ open("operations") }) { Text("確認画面を開く") }
    else if (url.startsWith("https://") || url.startsWith("http://")) {
        TextButton({ failed = runCatching { handler.openUri(url) }.isFailure }) { Text("ブラウザで開く") }
        if (failed) Note("ブラウザで開けませんでした")
    }
}

internal fun Made.reference(): Ref? {
    val data = JSONObject().put("kind", kind).put("label", title.take(300)).put("quote", summary.ifBlank { title }.take(8000))
    when (kind) {
        "image", "screen" -> data.put("made_id", id)
        "file" -> data.put("path", path ?: return null)
        "doc" -> data.put("node_id", nodeId ?: return null)
        "link" -> data.put("url", url ?: return null)
        else -> return null
    }
    return Ref(data)
}

@Composable
internal fun Side(store: WorkStore, target: SideTarget, close: () -> Unit, point: (Ref, String) -> Unit, open: (String) -> Unit) {
    val action = rememberAction(target)
    val client = LocalWorkHost.current?.client as? AuthenticatedClient
    val haptic = LocalHapticFeedback.current
    var versions by remember(target) { mutableStateOf(listOfNotNull(target.made)) }
    var id by remember(target) { mutableStateOf(target.id) }
    val item = versions.find { it.id == id }
    var selection by remember(target, id) { mutableStateOf(target.ref?.takeIf { id == target.id }) }
    val ref = selection ?: item?.reference()
    LaunchedEffect(target, action.revision) {
        if (target.made?.versions == 1) return@LaunchedEffect
        target.id?.let { key -> action.run {
            val loaded = store.api.versions(key).made
            if (loaded.none { it.id == key }) throw ProtocolError()
            versions = loaded
        } }
    }
    Dialog(close, DialogProperties(usePlatformDefaultWidth = false, decorFitsSystemWindows = false)) {
        Surface(Modifier.fillMaxSize()) {
            Column(Modifier.safeDrawingPadding().padding(horizontal = 12.dp)) {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    IconButton(close, Modifier.semantics { contentDescription = "戻る" }) { Mark("back") }
                    Text(item?.title ?: target.ref?.label ?: "作った物", Modifier.weight(1f), maxLines = 2, overflow = TextOverflow.Ellipsis)
                    (item?.url ?: ref?.url)?.let { OpenLink(it, open) }
                }
                if (versions.size > 1) Row(Modifier.horizontalScroll(rememberScrollState())) {
                    versions.forEach { version ->
                        FilterChip(version.id == id, { id = version.id }, { Text("第${version.version}版") })
                    }
                }
                if (client != null && ref?.kind == "file" && ref.path != null) {
                    val project by client.projectId.collectAsStateWithLifecycle()
                    val nav = FileNavigation(project, client.userId, client.role == "admin")
                    val path = ref.path.replace('\\', '/')
                    val directory = parentFolder(path)
                    if (nav.accepts(path) && nav.accepts(directory) && nav.owner(path) == nav.owner(directory)) {
                        TextButton({
                            client.files.position = FilePosition(project, nav.owner(path) != null, false, directory,
                                nav.apiPath(path), emptySet(), client.permissionRevision.value)
                            close()
                            open("filer")
                        }) { Text("ファイルで開く") }
                    }
                }
                ActionStatus(action)
                if (action.message != null) TextButton({ action.refresh() }) { Text("再読み込み") }
                Box(Modifier.weight(1f).fillMaxWidth()) {
                    key(id) {
                        when (item?.kind) {
                            "diff" -> Changes(store.api, item, versions, target.ref, selection) { selection = it }
                            "image", "screen", "file" -> Preview(store.api, item, selection) { selection = it }
                            else -> if (client != null && ref?.kind == "screen" && ref.picture != null &&
                                FileNavigation(null, client.userId, false).accepts(ref.picture)) {
                                FileMediaViewer(client, fileEndpoint(null), ref.picture, ref.label, FileMediaKind.Image, Modifier.fillMaxSize())
                            } else ReferenceContent(ref, close, open)
                        }
                    }
                }
                Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                    Text(ref?.label.orEmpty(), Modifier.weight(1f), maxLines = 2,
                        overflow = TextOverflow.Ellipsis, style = MaterialTheme.typography.bodySmall)
                    TextButton({ ref?.let { point(it, "ここについて教えてください。") } }, enabled = ref != null) { Text("聞く") }
                    Button({ ref?.let {
                        haptic.performHapticFeedback(HapticFeedbackType.Confirm)
                        point(it, "ここを直してください。")
                    } }, enabled = ref != null) { Text("直す") }
                }
            }
        }
    }
}

@Composable
private fun ReferenceContent(ref: Ref?, close: () -> Unit, open: (String) -> Unit) {
    Column(Modifier.verticalScroll(rememberScrollState())) {
        ref?.quote?.let { Text("指した時の内容"); Text(it) }
        val route = when (ref?.kind) {
            "doc" -> "docs/${ref.nodeId}"
            "task" -> "tasks/${ref.taskId}"
            "message" -> "work/${ref.chatId}/${ref.messageId}"
            else -> null
        }
        if (route != null) TextButton({ close(); open(route) }) { Text("開く") }
    }
}

internal fun lineRef(id: String, path: String, lines: List<DiffLine>, first: Int, last: Int): Ref? {
    val side = if (lines[first].new == null) "old" else "new"
    val section = lines.subList(minOf(first, last), maxOf(first, last) + 1)
    val numbers = section.map { (if (side == "old") it.old else it.new) ?: return null }
    val range = if (numbers.size == 1) numbers.first().toString() else "${numbers.first()}–${numbers.last()}"
    return Ref(JSONObject().put("kind", "diff").put("made_id", id).put("path", path).put("side", side)
        .put("line", numbers.first()).put("end", numbers.last()).put("label", "${path.takeLast(260)}:$range" + if (side == "old") "（変更前）" else "")
        .put("quote", section.joinToString("\n") { it.text }.take(8000)))
}

private fun DiffFile.position(ref: Ref?): Int {
    if (ref?.path != path || ref.line == null) return 0
    var index = 0
    for (hunk in hunks) {
        index++
        for (line in hunk.lines) {
            if ((if (ref.side == "old") line.old else line.new) == ref.line) return index
            index++
        }
    }
    return 0
}

@Composable
private fun Changes(api: WorkApi, made: Made, versions: List<Made>, initial: Ref?, selection: Ref?, select: (Ref?) -> Unit) {
    val prior = versions.filter { it.seen && it.version < made.version }.maxOfOrNull { it.version }
    var recent by remember(prior) { mutableStateOf(prior != null && initial == null) }
    var context by remember { mutableIntStateOf(3) }
    var wrap by remember { mutableStateOf(true) }
    val since = prior.takeIf { recent }
    Column {
        Row(Modifier.horizontalScroll(rememberScrollState()), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
            FilterChip(wrap, { wrap = !wrap }, { Text("折り返し") })
            FilterChip(context > 3, { context = if (context == 3) 100 else 3 }, { Text("周りの行") })
            if (prior != null) FilterChip(recent, { recent = !recent; select(null) }, { Text("前に見た時から") })
        }
        Load(api, made.id, since, context, fetch = {
            api.diff(made.id, since = since, context = context).files
        }) { files ->
            LaunchedEffect(made.id) { runCatching { api.seen(made.id) } }
            if (files.isEmpty()) { GuestEmpty("変更はありません"); return@Load }
            val pager = rememberPagerState(files.indexOfFirst { it.path == (selection ?: initial)?.path }.coerceAtLeast(0)) { files.size }
            val scope = rememberCoroutineScope()
            val strip = rememberLazyListState()
            LaunchedEffect(pager.currentPage) {
                strip.scrollToItem(pager.currentPage)
                if (selection?.path != files[pager.currentPage].path) select(null)
            }
            LazyRow(state = strip) {
                itemsIndexed(files) { i, file ->
                    TextButton({ scope.launch { pager.scrollToPage(i) } }) {
                        Text(buildAnnotatedString {
                            append("${i + 1}/${files.size}　${file.path}　")
                            withStyle(SpanStyle(color = MaterialTheme.aoiColors.success)) { append("+${file.added}") }
                            withStyle(SpanStyle(color = MaterialTheme.aoiColors.danger)) { append(" −${file.removed}") }
                            if (file.handle.isNotBlank()) append("　${file.handle}")
                        },
                            color = if (i == pager.currentPage) MaterialTheme.colorScheme.primary else MaterialTheme.colorScheme.onSurfaceVariant)
                    }
                }
            }
            HorizontalPager(pager, Modifier.fillMaxSize(), verticalAlignment = Alignment.Top) { i ->
                val file = files[i]
                if (file.cut) Load(api, made.id, file.path, since, context, fetch = {
                    api.diff(made.id, file.path, since, context).files.firstOrNull { it.path == file.path } ?: throw ProtocolError()
                }) { full -> DiffRows(made, full, wrap, initial, selection, select) }
                else DiffRows(made, file, wrap, initial, selection, select)
            }
        }
    }
}

@Composable
private fun DiffRows(made: Made, file: DiffFile, wrap: Boolean, initial: Ref?, selection: Ref?, select: (Ref?) -> Unit) {
    val haptic = LocalHapticFeedback.current
    val horizontal = rememberScrollState()
    var start by remember(file) { mutableStateOf<Pair<Int, Int>?>(null) }
    var warning by remember(file) { mutableStateOf<String?>(null) }
    Column {
        file.oldPath?.let { Note("変更前　$it") }
        if (file.binary) Note("バイナリファイルです")
        if (file.cut) Note("ファイルが大きいため差分を表示できません")
        warning?.let { Note(it) }
        if (start != null) TextButton({ start = null }) { Text("範囲選択をやめる") }
        val firstRow = remember(file, initial) { file.position(initial) }
        LazyColumn(Modifier.fillMaxSize(), state = rememberLazyListState(firstRow)) {
            file.hunks.forEachIndexed { h, hunk ->
                item { Text(hunk.head, style = MaterialTheme.typography.labelMedium) }
                itemsIndexed(hunk.lines) { j, line ->
                    val lineNo = if (selection?.side == "old") line.old else line.new
                    val marked = selection?.path == file.path && lineNo != null &&
                        lineNo in (selection.line ?: 0)..(selection.end ?: selection.line ?: 0)
                    val ink = when (line.kind) {
                        "add" -> MaterialTheme.aoiColors.success
                        "del" -> MaterialTheme.aoiColors.danger
                        else -> MaterialTheme.colorScheme.onSurface
                    }
                    val number = line.new ?: line.old
                    val sign = when (line.kind) { "add" -> "+"; "del" -> "−"; else -> " " }
                    Row(Modifier.fillMaxWidth().background(if (marked || start == (h to j)) MaterialTheme.colorScheme.secondaryContainer
                        else ink.copy(alpha = if (line.kind == "same") 0f else .08f))
                        .combinedClickable(onLongClickLabel = "範囲の始点", onLongClick = { start = h to j; warning = null },
                            onClick = {
                                val first = start
                                val ref = if (first == null || first.first == h)
                                    lineRef(made.id, file.path, hunk.lines, first?.second ?: j, j) else null
                                warning = if (ref == null) "変更箇所や変更前後をまたぐ範囲は選択できません" else null
                                start = null
                                if (ref != null) haptic.performHapticFeedback(HapticFeedbackType.TextHandleMove)
                                select(ref)
                            }).heightIn(min = 48.dp).padding(vertical = 6.dp), verticalAlignment = Alignment.CenterVertically) {
                        Text("$number $sign", Modifier.widthIn(min = 52.dp).padding(end = 8.dp), color = ink, style = MaterialTheme.typography.bodySmall)
                        Text(line.text, if (wrap) Modifier else Modifier.horizontalScroll(horizontal), color = ink,
                            fontFamily = FontFamily.Monospace, style = MaterialTheme.typography.bodySmall.copy(letterSpacing = androidx.compose.ui.unit.TextUnit.Unspecified), softWrap = wrap)
                    }
                }
            }
        }
    }
}

internal fun imageRef(item: Made, rect: Rect, width: Int, height: Int): Ref {
    val data = requireNotNull(item.reference()).json
    val area = listOf(rect.left, rect.top, rect.width, rect.height)
    val pixels = area.mapIndexed { i, value -> (value * if (i % 2 == 0) width else height).toInt() }
    if (item.kind == "screen") data.put("box", JSONArray(pixels)).put("window", JSONArray(listOf(width, height)))
    else data.put("area", JSONArray(area.map { it.toDouble().coerceIn(0.0, 1.0) }))
    return Ref(data.put("label", item.title.take(240) + "　${pixels[2]}×${pixels[3]}").put("quote",
        ("位置 " + pixels.joinToString(", ") + "\n" + item.summary).take(8000)))
}

private fun Ref.region(): Rect? {
    val (x, y, width, height) = area?.takeIf { it.size == 4 } ?: box?.takeIf { it.size == 4 }?.let { pixels ->
        val size = window ?: return null
        if (size.size != 2 || size.any { it <= 0.0 }) return null
        pixels.mapIndexed { i, n -> n / size[i % 2] }
    } ?: return null
    return Rect(x.toFloat(), y.toFloat(), (x + width).toFloat(), (y + height).toFloat())
}

@Composable
private fun Preview(api: WorkApi, item: Made, selection: Ref?, select: (Ref?) -> Unit) {
    val action = rememberAction(item.id)
    var bitmap by remember { mutableStateOf<ImageBitmap?>(null) }
    var text by remember { mutableStateOf<List<String>?>(null) }
    LaunchedEffect(action.revision) {
        action.run {
            val bytes = api.content(item.id)
            if (item.kind == "file" && !item.mime.orEmpty().startsWith("image/")) {
                text = withContext(Dispatchers.Default) {
                    require(bytes.size <= 2_000_000 && 0.toByte() !in bytes) { "この形式は表示できません" }
                    bytes.decodeToString(throwOnInvalidSequence = true).lines()
                }
            } else {
                bitmap = withContext(Dispatchers.Default) { decodeViewImage(bytes) }
            }
            runCatching { api.seen(item.id) }
        }
    }
    Column {
        ActionStatus(action)
        if (action.message != null) TextButton({ action.refresh() }) { Text("再読み込み") }
        text?.let { rows ->
            LazyColumn {
                itemsIndexed(rows) { n, line ->
                    Text(line, Modifier.fillMaxWidth().clickable {
                        item.reference()?.let { select(Ref(it.json.put("line", n + 1).put("quote", line.take(8000))
                            .put("label", item.title.take(250) + ":${n + 1}"))) }
                    }.padding(6.dp), color = if (selection?.line == n + 1) MaterialTheme.colorScheme.primary else LocalContentColor.current)
                }
            }
        }
        bitmap?.let { image ->
            var scale by remember { mutableFloatStateOf(1f) }
            var pan by remember { mutableStateOf(Offset.Zero) }
            var draw by remember { mutableStateOf(false) }
            val haptic = LocalHapticFeedback.current
            var rect by remember { mutableStateOf(selection?.region()) }
            Row(Modifier.horizontalScroll(rememberScrollState())) {
                if (item.kind != "file") FilterChip(draw, { draw = !draw }, { Text("範囲を指す") })
                TextButton({ scale = (scale * 1.5f).coerceAtMost(8f) }) { Text("拡大") }
                TextButton({ scale = 1f; pan = Offset.Zero; rect = null; select(null) }) { Text("元に戻す") }
            }
            val accent = MaterialTheme.colorScheme.primary
            Box(Modifier.fillMaxSize().clipToBounds(), contentAlignment = Alignment.Center) {
                Box(Modifier.aspectRatio(image.width.toFloat() / image.height)
                    .graphicsLayer { scaleX = scale; scaleY = scale; translationX = pan.x; translationY = pan.y }
                    .pointerInput(draw) {
                        if (!draw) detectTransformGestures { _, delta, factor, _ ->
                            scale = (scale * factor).coerceIn(1f, 8f)
                            val margin = (scale - 1f) / 2
                            pan = Offset((pan.x + delta.x * scale).coerceIn(-size.width * margin, size.width * margin),
                                (pan.y + delta.y * scale).coerceIn(-size.height * margin, size.height * margin))
                        } else {
                            var origin = Offset.Zero
                            fun unit(p: Offset) = Offset((p.x / size.width).coerceIn(0f, 1f), (p.y / size.height).coerceIn(0f, 1f))
                            detectDragGestures(onDragStart = { origin = unit(it); rect = null; select(null) },
                                onDragCancel = { rect = null },
                                onDragEnd = {
                                    rect?.takeUnless { it.isEmpty }?.let {
                                        haptic.performHapticFeedback(HapticFeedbackType.TextHandleMove)
                                        select(imageRef(item, it, item.width ?: image.width, item.height ?: image.height))
                                        draw = false
                                    }
                                }) { change, _ ->
                                val end = unit(change.position)
                                rect = Rect(minOf(origin.x, end.x), minOf(origin.y, end.y), maxOf(origin.x, end.x), maxOf(origin.y, end.y))
                            }
                        }
                    }) {
                    Image(image, item.title, Modifier.fillMaxSize())
                    Canvas(Modifier.fillMaxSize()) {
                        rect?.let { drawRect(accent, Offset(it.left * size.width, it.top * size.height),
                            androidx.compose.ui.geometry.Size(it.width * size.width, it.height * size.height), style = Stroke(2.dp.toPx() / scale)) }
                    }
                }
            }
        }
    }
}
