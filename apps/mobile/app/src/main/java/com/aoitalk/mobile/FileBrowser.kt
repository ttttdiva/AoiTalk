package com.aoitalk.mobile

import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import android.graphics.BitmapFactory
import androidx.compose.foundation.*
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.grid.GridCells
import androidx.compose.foundation.lazy.grid.LazyVerticalGrid
import androidx.compose.foundation.lazy.grid.rememberLazyGridState
import androidx.compose.foundation.lazy.grid.items
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.ImageBitmap
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.graphics.drawscope.scale
import androidx.compose.ui.graphics.vector.PathParser
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.*
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import java.util.Locale

internal data class FileTile(
    val path: String, val name: String, val directory: Boolean, val size: Long = -1,
    val modified: String = "", val count: Int = -1,
)

internal data class FileTransfer(val entries: List<FileTile>, val move: Boolean) {
    fun accepts(destination: String): Boolean = entries.isNotEmpty() && entries.none { entry ->
        val source = entry.path.trimEnd('/')
        val target = destination.trimEnd('/')
        target == parentFolder(source) || target == source || entry.directory && target.startsWith("$source/")
    }
}

internal fun fileDisplayPath(
    path: String, home: String, project: Boolean, local: Boolean = false, projectName: String? = null,
): String {
    val prefix = when {
        local -> "ローカル / ユーザー"
        project -> "サーバー / " + (projectName?.takeIf { it.isNotBlank() } ?: "プロジェクト")
        else -> "サーバー / ユーザー"
    }
    return when {
        local -> prefix + (if (path.isBlank()) "" else "/$path")
        path == home -> prefix
        path.startsWith("$home/") -> prefix + path.removePrefix(home)
        else -> "サーバー / " + path.ifBlank { "ルート" }
    }
}

internal fun fileCaption(entry: FileTile): String = when {
    entry.directory -> if (entry.count >= 0) "${entry.count}件" else "フォルダ"
    entry.size < 0 -> "ファイル"
    entry.size < 1024 -> "${entry.size} B"
    entry.size < 1024 * 1024 -> String.format(Locale.ROOT, "%.1f KB", entry.size / 1024.0)
    entry.size < 1024L * 1024 * 1024 -> String.format(Locale.ROOT, "%.1f MB", entry.size / 1048576.0)
    else -> String.format(Locale.ROOT, "%.1f GB", entry.size / 1073741824.0)
}

internal fun displayedFiles(entries: List<FileTile>, search: String, order: String): List<FileTile> {
    val hits = entries.filter { it.name.contains(search.trim(), ignoreCase = true) }
    return when (order) {
        "name" -> hits.sortedBy { it.name.lowercase() }
        "date" -> hits.sortedByDescending { it.modified }
        "size" -> hits.sortedByDescending { it.size }
        else -> hits
    }.sortedByDescending { it.directory }
}

internal fun copyFilePath(context: Context, value: String) {
    context.getSystemService(ClipboardManager::class.java)?.setPrimaryClip(ClipData.newPlainText("Files", value))
}

@Composable
internal fun FileSourceBar(
    device: Boolean, project: Boolean, hasProject: Boolean, enabled: Boolean,
    select: (String) -> Unit,
) {
    val colors = MaterialTheme.colorScheme
    val aoi = MaterialTheme.aoiColors
    Row(Modifier.fillMaxWidth().background(colors.surface).horizontalScroll(rememberScrollState()),
        horizontalArrangement = Arrangement.spacedBy(4.dp),
        verticalAlignment = Alignment.CenterVertically) {
        @Composable fun option(id: String, label: String, active: Boolean, available: Boolean = true) {
            Surface(onClick = { select(id) }, enabled = enabled && available, shape = RoundedCornerShape(18.dp),
                color = if (active) aoi.chipSelectedContainer else aoi.chipContainer,
                modifier = Modifier.semantics { selected = active }) {
                Text(label, Modifier.padding(horizontal = 9.dp, vertical = 7.dp), maxLines = 1,
                    style = MaterialTheme.typography.labelLarge,
                    color = when {
                        !available -> colors.onSurface.copy(alpha = .38f)
                        active -> aoi.onChipSelectedContainer
                        else -> colors.onSurfaceVariant
                    })
            }
        }
        option("device", "ローカル", device)
        option("server", "サーバー", !device)
        if (!device) {
            Spacer(Modifier.width(4.dp))
            option("project", "プロジェクト", project, hasProject)
            option("personal", "ユーザー", !project)
        }
    }
}

/** Icon-only actions for the current selection. Labels stay as accessibility names. */
@Composable
internal fun FileSelectionBar(
    count: Int, clear: () -> Unit, selectAll: () -> Unit, copy: (() -> Unit)?, move: (() -> Unit)?,
    delete: (() -> Unit)?, download: (() -> Unit)?,
) {
    val background = MaterialTheme.aoiColors.toolbarSurface
    Row(Modifier.fillMaxWidth().background(background), verticalAlignment = Alignment.CenterVertically) {
        FileIcon("選択を解除", FileIcons.Close, onClick = clear)
        Text("${count}件選択", Modifier.weight(1f).padding(horizontal = 6.dp), maxLines = 1,
            overflow = TextOverflow.Ellipsis, style = MaterialTheme.typography.bodyMedium)
        FileIcon("すべて選択", "M3 3H21V21H3ZM7 12L11 16L17 8", onClick = selectAll)
        FileIcon("コピー", "M8 8H20V22H8ZM4 16H3V3H15V4", copy != null) { copy?.invoke() }
        FileIcon("移動", "M9 6A3 3 0 0 1 3 6A3 3 0 0 1 9 6ZM9 18A3 3 0 0 1 3 18A3 3 0 0 1 9 18ZM8.6 8.2L20 19M8.6 15.8L20 5",
            move != null) { move?.invoke() }
        FileIcon("ダウンロード", FileIcons.Download, download != null) { download?.invoke() }
        FileIcon("削除", "M4 7H20M9 7V4H15V7M6 7L7 21H17L18 7M10 11V17M14 11V17", delete != null) { delete?.invoke() }
    }
}

@Composable
internal fun FileGlyph(pathData: String, color: Color = LocalContentColor.current) {
    val path = remember(pathData) { PathParser().parsePathString(pathData).toPath() }
    Canvas(Modifier.size(23.dp)) {
        scale(size.width / 24f, pivot = androidx.compose.ui.geometry.Offset.Zero) {
            drawPath(path, color, style = Stroke(1.8f, cap = androidx.compose.ui.graphics.StrokeCap.Round,
                join = androidx.compose.ui.graphics.StrokeJoin.Round))
        }
    }
}

@Composable
internal fun FileIcon(
    label: String, pathData: String, enabled: Boolean = true, active: Boolean = false,
    onClick: () -> Unit,
) {
    IconButton(onClick, enabled = enabled, modifier = Modifier.size(40.dp).semantics {
        contentDescription = label
        if (active) selected = true
    }) {
        FileGlyph(pathData, if (active) MaterialTheme.colorScheme.primary else LocalContentColor.current)
    }
}

internal data class FileCommand(
    val title: String, val enabled: Boolean = true, val icon: String? = null,
    val active: Boolean = false, val run: () -> Unit,
)

// Toolbar icon paths (24-unit stroke drawings, same style as FileIcon).
internal object FileIcons {
    const val Search = "M10 4a6 6 0 1 0 0 12 6 6 0 0 0 0-12ZM15 15L21 21"
    const val Bookmark = "M6 3H18V21L12 16L6 21Z"
    const val Sort = "M4 6H14M4 12H11M4 18H8M17 4V20M13 16L17 20L21 16"
    const val Forward = "M4 12H20M13 5L20 12L13 19"
    const val History = "M4 5V11H10M5 11a8 8 0 1 1-1 6M12 8V12L15 14"
    const val Download = "M12 3V15M7 10L12 15L17 10M4 20H20"
    const val Undo = "M9 14L4 9L9 4M4 9H14A6 6 0 0 1 14 21H11"
    const val Redo = "M15 14L20 9L15 4M20 9H10A6 6 0 0 0 10 21H13"
    const val Lock = "M6 11H18V21H6ZM8 11V7A4 4 0 0 1 16 7V11"
    const val Close = "M5 5L19 19M19 5L5 19"
    const val Check = "M4 12L10 18L20 6"
    const val Expand = "M4 9V4H9M15 4H20V9M20 15V20H15M9 20H4V15"
    const val Play = "M8 4L20 12L8 20Z"
    const val Pause = "M8 5V19M16 5V19"
    const val Replay = "M4 5V11H10M5 11a8 8 0 1 1-1 6"
    const val Rewind = "M11 5L4 12L11 19M20 5L13 12L20 19"
    const val Skip = "M13 5L20 12L13 19M4 5L11 12L4 19"
}

@Composable
internal fun FileMenu(label: String, actions: List<FileCommand>, create: Boolean = false) {
    var expanded by remember { mutableStateOf(false) }
    Box {
        FileIcon(label, if (create) "M3 3H21V21H3ZM12 7V17M7 12H17" else "M12 5v.45M12 11.8v.45M12 18.5v.45",
            actions.any { it.enabled }) { expanded = true }
        AoiDropdownMenu(
            expanded = expanded,
            onDismissRequest = { expanded = false },
            entries = actions.map { action ->
                AoiMenuEntry(
                    label = action.title,
                    selected = action.active,
                    enabled = action.enabled,
                    onClick = action.run,
                )
            },
        )
    }
}

@OptIn(ExperimentalFoundationApi::class)
@Composable
internal fun FileToolbar(
    path: String, display: String, grid: Boolean, toggleGrid: () -> Unit, back: (() -> Unit)?, up: (() -> Unit)?,
    home: (() -> Unit)?, create: List<FileCommand>, actions: List<FileCommand>,
    openPathEnabled: Boolean = true, pathOpen: Boolean = false, openPath: () -> Unit,
) {
    val context = LocalContext.current
    val colors = MaterialTheme.colorScheme
    val aoi = MaterialTheme.aoiColors
    val background = aoi.toolbarSurface
    Row(Modifier.fillMaxWidth().background(background)) {
        FileIcon("前のフォルダーへ戻る", "M20 12H4M11 5L4 12L11 19", back != null) { back?.invoke() }
        FileIcon("上のフォルダーへ", "M12 20V4M5 11L12 4L19 11", up != null) { up?.invoke() }
        FileIcon("現在の領域のホームへ", "M3 11L12 3L21 11V21H14V14H10V21H3Z", home != null) { home?.invoke() }
        FileMenu("新規作成", create, true)
        Spacer(Modifier.weight(1f))
        // Former overflow-menu items are direct icon buttons now, in the
        // order given by the caller (search first), with the list/grid
        // toggle rightmost.
        actions.forEach { action ->
            FileIcon(action.title, requireNotNull(action.icon), action.enabled, action.active) { action.run() }
        }
        FileIcon(if (grid) "リスト表示" else "グリッド表示",
            if (grid) "M4 5h1M9 5h11M4 12h1M9 12h11M4 19h1M9 19h11"
            else "M4 4h6v6H4ZM14 4h6v6h-6ZM4 14h6v6H4ZM14 14h6v6h-6Z", onClick = toggleGrid)
    }
    Row(Modifier.fillMaxWidth().background(background), verticalAlignment = Alignment.CenterVertically) {
        Text(display, modifier = Modifier.weight(1f)
            .combinedClickable(onClickLabel = "パスを指定", onLongClickLabel = "パスをコピー",
                onLongClick = { copyFilePath(context, path) }, onClick = { if (openPathEnabled) openPath() })
            .padding(horizontal = 6.dp, vertical = 9.dp), color = colors.onSurfaceVariant,
            style = MaterialTheme.typography.bodySmall, maxLines = 2, overflow = TextOverflow.Ellipsis)
        Surface(
            onClick = openPath,
            enabled = openPathEnabled,
            shape = RoundedCornerShape(16.dp),
            color = if (pathOpen) aoi.chipSelectedContainer else aoi.chipContainer,
            modifier = Modifier.padding(end = 2.dp).semantics {
                contentDescription = "パス指定移動"
                if (pathOpen) selected = true
            },
        ) {
            Text(
                "パス指定",
                Modifier.padding(horizontal = 10.dp, vertical = 7.dp),
                maxLines = 1,
                style = MaterialTheme.typography.labelMedium,
                color = when {
                    !openPathEnabled -> colors.onSurface.copy(alpha = .38f)
                    pathOpen -> aoi.onChipSelectedContainer
                    else -> colors.onSurfaceVariant
                },
            )
        }
        FileIcon("現在のパスをコピー", "M8 8H20V22H8ZM4 16H3V3H15V4") { copyFilePath(context, path) }
    }
}

@Composable
private fun FileArtwork(entry: FileTile, grid: Boolean, client: MobileClient?) {
    val ext = entry.name.substringAfterLast('.', "").lowercase()
    val media = when {
        entry.directory -> null
        ext in listOf("jpg", "jpeg", "png", "webp", "gif", "bmp") -> "image"
        ext in listOf("mp4", "webm", "mov", "mkv") -> "video"
        else -> null
    }
    var bitmap by remember(client, entry.path, entry.modified) { mutableStateOf<ImageBitmap?>(null) }
    if (media != null && client != null) LaunchedEffect(client, entry.path, entry.modified) {
        val epoch = client.permissionRevision.value
        try {
            val query = if (media == "image") mapOf("path" to entry.path, "size" to "320") else mapOf("path" to entry.path)
            val bytes = client.mediaBytes("/api/explorer/$media-thumbnail", 2 * 1024 * 1024, query)
            val decoded = withContext(Dispatchers.Default) {
                val bounds = BitmapFactory.Options().apply { inJustDecodeBounds = true }
                BitmapFactory.decodeByteArray(bytes, 0, bytes.size, bounds)
                if (maxOf(bounds.outHeight, bounds.outWidth) in 1..2048)
                    BitmapFactory.decodeByteArray(bytes, 0, bytes.size)?.asImageBitmap() else null
            }
            if (client.permissionRevision.value == epoch) bitmap = decoded
        } catch (cancel: CancellationException) { throw cancel }
        catch (_: Exception) { /* Unsupported media keeps its file type icon. */ }
    }
    val edge = if (grid) 104.dp else 32.dp
    val aoi = MaterialTheme.aoiColors
    val document = ext in setOf("md", "markdown", "txt", "json", "csv", "py", "kt", "js", "ts")
    val tint = if (entry.directory) aoi.folderTint else aoi.fileTint
    val container = if (entry.directory) aoi.folderContainer else aoi.fileContainer
    val image = bitmap
    Box(Modifier.size(edge).background(container, RoundedCornerShape(8.dp)), contentAlignment = Alignment.Center) {
        if (image != null) Image(image, null, Modifier.fillMaxSize(), contentScale = ContentScale.Crop)
        else {
            val path = remember(entry.directory, document) { PathParser().parsePathString(
                if (entry.directory) "M2 6Q2 4 4 4H9L11 6H20Q22 6 22 8V18Q22 20 20 20H4Q2 20 2 18Z"
                else if (document) "M10 21H4V3H14L19 8V11M14 3V8H19M8 12H14M8 16H11M13 21L14 18L20 12L22 14L16 20Z"
                else "M5 2H14L19 7V22H5ZM14 2V7H19").toPath() }
            Canvas(Modifier.size(if (grid) 38.dp else 26.dp)) {
                scale(size.width / 24f, pivot = androidx.compose.ui.geometry.Offset.Zero) {
                    drawPath(path, tint.copy(alpha = if (entry.directory) .34f else .10f))
                    drawPath(path, tint, style = Stroke(1.3f))
                }
            }
            if (!entry.directory && !document) Text(ext.uppercase().take(4), fontSize = if (grid) 11.sp else 8.sp,
                maxLines = 1, color = tint)
        }
    }
}

@OptIn(ExperimentalFoundationApi::class)
@Composable
internal fun FileTiles(
    entries: List<FileTile>, grid: Boolean, client: MobileClient? = null,
    selectedPaths: Set<String> = emptySet(), select: ((FileTile) -> Unit)? = null,
    scrollScope: List<Any?>? = null,
    pull: PullState? = null, onPullRefresh: (() -> Unit)? = null, note: (FileTile) -> String? = { null },
    commands: (FileTile) -> List<FileCommand>, open: (FileTile) -> Unit,
) {
    val scroll = LocalFilesState.current?.fileScroll
    val (index, offset) = scrollScope?.let { scroll?.restore(it) } ?: (0 to 0)
    val state = key(scrollScope) { rememberLazyGridState(index, offset) }
    DisposableEffect(state, scrollScope) {
        onDispose {
            if (scrollScope != null) scroll?.save(scrollScope, state.firstVisibleItemIndex, state.firstVisibleItemScrollOffset)
        }
    }
    if (pull != null && onPullRefresh != null) {
        PullRefresh(pull, onPullRefresh, Modifier.fillMaxSize()) {
            FileGrid(entries, grid, client, selectedPaths, select, state, note, commands, open)
        }
    } else {
        FileGrid(entries, grid, client, selectedPaths, select, state, note, commands, open)
    }
}

@OptIn(ExperimentalFoundationApi::class)
@Composable
private fun FileGrid(
    entries: List<FileTile>, grid: Boolean, client: MobileClient?,
    selectedPaths: Set<String>, select: ((FileTile) -> Unit)?,
    state: androidx.compose.foundation.lazy.grid.LazyGridState, note: (FileTile) -> String?,
    commands: (FileTile) -> List<FileCommand>, open: (FileTile) -> Unit,
) {
    LazyVerticalGrid(columns = GridCells.Fixed(if (grid) 3 else 1), modifier = Modifier.fillMaxSize(), state = state,
        contentPadding = PaddingValues(top = if (grid) 12.dp else 4.dp, bottom = 12.dp),
        horizontalArrangement = Arrangement.spacedBy(6.dp)) {
        items(entries, key = { it.path }) { entry ->
            val chosen = entry.path in selectedPaths
            val selecting = selectedPaths.isNotEmpty()
            val activate = { if (selecting && select != null) select(entry) else open(entry) }
            Box(Modifier.fillMaxWidth().background(
                if (chosen) MaterialTheme.colorScheme.primaryContainer else Color.Transparent,
                RoundedCornerShape(8.dp)).semantics { selected = chosen }
                .combinedClickable(onClick = activate, onLongClick = select?.let { choose -> { choose(entry) } })) {
                if (grid) Column(Modifier.fillMaxWidth().padding(top = 8.dp, bottom = 6.dp),
                    horizontalAlignment = Alignment.CenterHorizontally) {
                    FileArtwork(entry, true, client)
                    Spacer(Modifier.height(7.dp))
                    Text(entry.name, style = MaterialTheme.typography.bodySmall, textAlign = TextAlign.Center,
                        maxLines = 2, minLines = 2, overflow = TextOverflow.Ellipsis)
                    Text(note(entry) ?: fileCaption(entry), style = MaterialTheme.typography.labelSmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant, maxLines = 1)
                } else Row(Modifier.heightIn(min = 50.dp).padding(start = 6.dp, end = 48.dp),
                    verticalAlignment = Alignment.CenterVertically) {
                    FileArtwork(entry, false, client)
                    Spacer(Modifier.width(9.dp))
                    Column {
                        Text(entry.name, maxLines = 1, overflow = TextOverflow.Ellipsis, style = MaterialTheme.typography.bodyMedium)
                        Text(listOf(note(entry).orEmpty(), fileCaption(entry), dateLabel(entry.modified)).filter { it.isNotBlank() }.joinToString(" · "),
                            style = MaterialTheme.typography.bodySmall, maxLines = 1, color = MaterialTheme.colorScheme.onSurfaceVariant)
                    }
                }
                Box(Modifier.align(if (grid) Alignment.TopEnd else Alignment.CenterEnd)) {
                    if (!selecting) FileMenu(entry.name + " の操作", commands(entry))
                    else if (chosen) Text("✓", Modifier.padding(8.dp), color = MaterialTheme.colorScheme.primary)
                }
            }
        }
    }
}
