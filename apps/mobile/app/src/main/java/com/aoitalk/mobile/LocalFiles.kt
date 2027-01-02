package com.aoitalk.mobile

import androidx.activity.compose.BackHandler
import androidx.compose.foundation.ScrollState
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyListState
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.ui.platform.LocalContext
import androidx.compose.foundation.text.input.TextFieldState
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.TextRange
import androidx.compose.ui.unit.dp
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject

/** Virtual folders in the account's encrypted store. No host or server path is resolved here. */
internal fun localPath(raw: String): String {
    val parts = raw.trim().replace('\\', '/').trim('/').split('/').filter { it.isNotEmpty() }
    require(parts.none { it == "." || it == ".." || ':' in it || it.any(Char::isISOControl) })
    return parts.joinToString("/")
}

// Owned by AppModel for one authenticated session. File contents never
// enter a saved instance-state Bundle and are dropped on account changes.
internal class WorkspaceScreenState {
    val stack = mutableStateListOf("today")
    /** The conversation on screen, reopened when the app comes back. Null for a new draft. */
    var lastChat by mutableStateOf<String?>(null)
    /** A room page the sidebar asked for: (conversation or null for any, page). */
    var roomRequest by mutableStateOf<Pair<String?, String>?>(null)
    val taskScroll = TabScroll()
    val chatScroll = TabScroll()
    val following = TabSlot<MutableState<Boolean>>()
    val calendarScroll = TabScroll()
    val calendar = CalendarSnapshotCache()
    val calendarOptions = TabSlot<CalendarOptions>()
    val tasks = TabSlot<TaskResult>()
    val taskOptions = TabSlot<TaskTabOptions>()
    var taskVersion by mutableIntStateOf(0)
    val docs = TabSlot<com.aoitalk.mobile.docs.DocsBranch>()
    val docsOptions = TabSlot<com.aoitalk.mobile.docs.DocsOptions>()
    val docsSearch = TabSlot<com.aoitalk.mobile.docs.Results>()
    val docsPages = com.aoitalk.mobile.docs.DocsPageCache()
    val files = TabSlot<Pair<JsonReply, List<FileTile>>>()
    val fileOptions = TabSlot<FileOptions>()
    val fileOrder = mutableStateOf("default")
    val fileGrid = mutableStateOf(false)
    val fileGridChosen = mutableStateOf(false)
    val localGrid = mutableStateOf(true)
    val localCatalog = TabSlot<Pair<JSONObject, Boolean>>()
    val localFolder = mutableStateOf("")
    val localOptions = TabSlot<FileOptions>()
    val docsScroll = TabScroll()
    val fileScroll = TabScroll()
    var editing: LocalTextEdit? = null
    val localWrites = Mutex()
}
// Store coordinates only, never the previous composition, rows or actions.
internal class TabScroll {
    private var scope: List<Any?>? = null
    private var position = 0 to 0

    fun restore(key: List<Any?>) = if (key == scope) position else 0 to 0

    fun save(key: List<Any?>, index: Int, offset: Int) {
        scope = key
        position = index to offset
    }
}

@Composable
internal fun rememberTabListState(scroll: TabScroll?, vararg keys: Any?): LazyListState {
    val scope = keys.toList()
    val state = key(scope) {
        val (index, offset) = scroll?.restore(scope) ?: (0 to 0)
        rememberLazyListState(index, offset)
    }
    DisposableEffect(state) {
        onDispose { scroll?.save(scope, state.firstVisibleItemIndex, state.firstVisibleItemScrollOffset) }
    }
    return state
}

/** One device-local text. It stays with the session until its text is stored and the editor is closed. */
internal class LocalTextEdit(path: String, original: String) {
    var path = path
        private set
    private var original = original
    private var writing = original
    val input = TextFieldState(original, TextRange.Zero)
    val scroll = ScrollState(0)
    val text: String get() = input.text.toString()

    /** The library with this text in it, or null when nothing changed. A text that was replaced
     * in the meantime is not overwritten: this one goes beside it under a numbered name. */
    fun storedIn(library: JSONObject): JSONObject? {
        val current = text
        if (current == original) return null
        val next = JSONObject(library.toString())
        val files = next.optJSONObject("files") ?: JSONObject()
        if (files.has(path) && files.optString(path) != original) {
            val folder = parentFolder(path).let { if (it.isEmpty()) "" else "$it/" }
            val name = path.removePrefix(folder)
            path = generateSequence(2) { it + 1 }.map { folder + numberedFileName(name, it) }.first { !files.has(it) }
        }
        writing = current
        return next.put("files", files.put(path, current))
    }

    /** The library returned by [storedIn] reached the device store. */
    fun stored() { original = writing }
}
internal val LocalFilesState = staticCompositionLocalOf<WorkspaceScreenState?> { null }

private const val CATALOG = "files.local.v1"

@Composable
internal fun LocalFiles(client: AuthenticatedClient, server: () -> Unit) {
    val action = rememberAction(client)
    val screens = LocalFilesState.current ?: remember(client) { WorkspaceScreenState() }
    var folder by screens.localFolder
    var current by remember(client) { mutableStateOf(screens.editing?.path) }
    var input by rememberSaveable(folder) { mutableStateOf(folder) }
    var name by rememberSaveable(folder) { mutableStateOf("") }
    val context = LocalContext.current
    val options = screens.localOptions.state(folder) { FileOptions() }
    var grid by screens.localGrid
    var direct by rememberSaveable(folder) { mutableStateOf(false) }
    var creating by rememberSaveable(folder) { mutableStateOf<String?>(null) }
    var searching by options.searching
    var search by options.search
    var oldFolder by remember(client) { mutableStateOf<String?>(null) }
    val old = remember(context) { ExistingMobile(context.applicationContext) }
    fun oldRoot() = old.oldUserDirectory(client.account)
    val history = remember { mutableStateListOf<String>() }
    if (current == null && oldFolder == null) FileSourceBar(true, false, false, !action.busy) { if (it == "server") server() }
    BackHandler(current == null && (history.isNotEmpty() || searching)) {
        if (action.busy) return@BackHandler
        if (searching) { searching = false; search = ""; return@BackHandler }
        folder = history.removeAt(history.lastIndex)
    }
    val pull = rememberPullState()
    TabLoad(client, screens.localCatalog, CATALOG, action.revision, "ファイルを読み込み中…",
        onFetchingChange = pull::loadBusy, fetch = {
        val oldData = withContext(Dispatchers.IO) {
            runCatching { oldRoot()?.list()?.isNotEmpty() == true }.getOrDefault(false)
        }
        val catalog = client.readLocal(CATALOG) ?: if (oldData) JSONObject()
            else JSONObject().put("files", JSONObject().put("memo.md", "# memo\n"))
        catalog to oldData
    }) { (library, canRecover), currentCatalog ->
        val folders = library.optJSONArray("folders") ?: JSONArray()
        val leaves = library.optJSONObject("files") ?: JSONObject()
        val routes = List(folders.length(), folders::getString)
        fun enter(destination: String) {
            val value = runCatching { localPath(destination) }.getOrNull()
            if (value == null || value != "" && value !in routes) {
                action.message = "この端末内に該当するフォルダがありません。"
                return
            }
            if (value != folder) {
                history.add(folder)
                folder = value
            }
            action.message = null
        }
        val previous = oldFolder
        if (previous != null) {
            fun goBack() {
                if (!action.busy) oldFolder = if (previous.isEmpty()) null else parentFolder(previous)
            }
            BackHandler { goBack() }
            WorkspaceHeaderActions(emptyList(), dirty = action.busy, overrideTitle = "旧版の端末ファイル", onBack = ::goBack)
            Text("旧版 / ユーザー" + if (previous.isEmpty()) "" else " / $previous", Modifier.padding(10.dp))
            ActionStatus(action)
            Load(client, previous, fetch = {
                withContext(Dispatchers.IO) { legacyDirectoryEntries(checkNotNull(oldRoot()), previous) }
            }) { items ->
                fun recover(entry: FileTile) {
                    if (action.busy) return
                    if (entry.directory) { oldFolder = entry.path; return }
                    if (!legacyTextFile(entry)) {
                        action.message = "この形式またはサイズは取り込めません。旧版の原本は残っています。"
                        return
                    }
                    action.run {
                        val text = withContext(Dispatchers.IO) { readLegacyText(checkNotNull(oldRoot()), entry) }
                        val target = screens.localWrites.withLock {
                            val latest = client.readLocal(CATALOG) ?: library
                            val data = JSONObject(latest.toString())
                            val files = data.optJSONObject("files") ?: JSONObject()
                            val dirs = data.optJSONArray("folders") ?: JSONArray()
                            val existing = List(dirs.length(), dirs::getString).toSet()
                            var target = entry.name
                            var index = 1
                            while (files.has(target) || target in existing) target = "旧版 ${index++} " + entry.name
                            files.put(target, text)
                            screens.localCatalog.invalidate()
                            client.writeLocal(CATALOG, data.put("files", files).put("folders", dirs))
                            target
                        }
                        oldFolder = null
                        folder = ""
                        current = target
                        action.refresh("現在の端末内にコピーしました。")
                    }
                }
                if (items.isEmpty()) Notice("このフォルダは空です。")
                else FileTiles(items, false, commands = { item ->
                    listOf(FileCommand(if (item.directory) "開く" else "端末にコピー", !action.busy) { recover(item) })
                }, open = ::recover)
            }
            return@TabLoad
        }
        val active = current
        if (active != null) {
            if (!currentCatalog && screens.editing == null && !leaves.has(active)) return@TabLoad
            val edit = remember(active, library) {
                screens.editing?.takeIf { it.path == active } ?: LocalTextEdit(active, leaves.optString(active))
                    .also { screens.editing = it }
            }
            suspend fun store(): Boolean = screens.localWrites.withLock {
                val next = edit.storedIn(client.readLocal(CATALOG) ?: library) ?: return@withLock false
                screens.localCatalog.invalidate()
                client.writeLocal(CATALOG, next)
                edit.stored()
                true
            }
            fun leave() = action.run {
                store()
                screens.editing = null
                current = null
                action.refresh()
            }
            BackHandler { leave() }
            WorkspaceHeaderActions(emptyList(), hideHeader = true)
            Column(Modifier.fillMaxSize()) {
                FileBar(active.substringAfterLast('/'), ::leave) { UndoIcons(edit.input) }
                action.message?.let { text ->
                    FileStrip(text) { FileIcon("閉じる", FileIcons.Close) { action.message = null } }
                }
                val save = { client.files.launch { store() } }
                AutoSave(edit.input, keep = { save() }, leave = { if (screens.editing === edit) save() }, wake = {})
                FileText(edit.input, edit.scroll, readOnly = false, Modifier.weight(1f))
            }
            return@TabLoad
        }
        FileToolbar(folder.ifBlank { "/" }, fileDisplayPath(folder, "", false, local = true), grid, { grid = !grid },
            back = if (history.isEmpty() || action.busy) null else { { folder = history.removeAt(history.lastIndex) } },
            up = if (folder.isEmpty() || action.busy) null else { { enter(parentFolder(folder)) } },
            home = if (folder.isEmpty() || action.busy) null else { { enter("") } },
            create = listOf(
                FileCommand("新しいテキストファイル", !action.busy) { direct = false; name = ""; creating = "file" },
                FileCommand("新しいフォルダー", !action.busy) { direct = false; name = ""; creating = "folder" },
            ),
            actions = listOfNotNull(
                FileCommand(if (searching) "検索を閉じる" else "検索",
                    icon = FileIcons.Search, active = searching) {
                    searching = !searching; search = ""
                },
                if (canRecover) FileCommand("旧版の端末ファイル", !action.busy,
                    icon = FileIcons.History) { oldFolder = "" } else null,
            ),
            openPathEnabled = !action.busy,
            pathOpen = direct,
        ) {
            if (direct) direct = false
            else { creating = null; input = folder; direct = true }
        }
        BackHandler(direct || creating != null) {
            if (!action.busy) { direct = false; creating = null }
        }
        if (direct) InlineFileField("フォルダのパス", input, { input = it }, "移動", true, action.busy,
            { direct = false }, { direct = false; enter(input) })
        creating?.let { kind ->
            val child = fileEntryName(name, text = kind == "file")
            val safe = child?.let { localPath(if (folder.isEmpty()) it else "$folder/$it") }
            val valid = currentCatalog && !action.busy && safe != null && safe !in routes && !leaves.has(safe)
            InlineFileField(if (kind == "file") "ファイル名" else "フォルダ名",
                name, { name = it }, "作成", valid, action.busy, { creating = null }) {
                val target = requireNotNull(safe)
                action.run {
                    screens.localWrites.withLock {
                        val latest = client.readLocal(CATALOG) ?: library
                        val next = JSONObject(latest.toString())
                        val dirs = next.optJSONArray("folders") ?: JSONArray()
                        val files = next.optJSONObject("files") ?: JSONObject()
                        if (files.has(target) || (0 until dirs.length()).any { dirs.optString(it) == target }) {
                            action.refresh("同名のファイルまたはフォルダがあります。")
                            return@run
                        }
                        if (kind == "folder") dirs.put(target) else files.put(target, "")
                        screens.localCatalog.invalidate()
                        client.writeLocal(CATALOG, next.put("folders", dirs).put("files", files))
                    }
                    creating = null
                    name = ""
                    if (kind == "file") current = target
                    action.refresh()
                }
            }
        }
        if (canRecover && folder.isEmpty() && !direct && creating == null && !searching) {
            TextButton({ oldFolder = "" }, enabled = !action.busy) { Text("旧版の端末ファイルを確認") }
        }
        if (searching) TextFieldLine("このフォルダ内を検索", search, { search = it })
        ActionStatus(action)
        val entries = remember(library, folder) {
            val directories = routes.filter { parentFolder(it) == folder }.map {
                FileTile(it, it.substringAfterLast('/'), true)
            }
            val files = leaves.keys().asSequence().filter { parentFolder(it) == folder }.map {
                FileTile(it, it.substringAfterLast('/'), false, leaves.optString(it).toByteArray().size.toLong())
            }
            (directories + files).distinctBy { it.path }
        }
        val shown = remember(entries, search) { displayedFiles(entries, search, "default") }
        fun open(item: FileTile) {
            if (currentCatalog && !action.busy) {
                if (item.directory) enter(item.path) else current = item.path
            }
        }
        Box(Modifier.fillMaxSize()) {
        FileTiles(shown, grid, scrollScope = listOf("local", folder, grid, search),
            pull = pull, onPullRefresh = {
                if (!action.busy && pull.start()) action.refresh()
            }, commands = { item ->
            listOf(
                FileCommand("開く", !action.busy) { open(item) },
                FileCommand("パスをコピー") { copyFilePath(context, item.path) },
            )
        }, open = ::open)
        if (shown.isEmpty()) {
            Box(Modifier.fillMaxWidth().padding(top = 24.dp),
                contentAlignment = androidx.compose.ui.Alignment.TopCenter) {
                Notice(if (entries.isEmpty()) "このフォルダは空です。" else "一致するファイルがありません。")
            }
        }
        }
    }
}
