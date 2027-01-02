package com.aoitalk.mobile

import androidx.activity.compose.BackHandler
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.*
import androidx.compose.ui.platform.LocalContext
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONObject

internal fun FileNavigation.tiles(at: String, data: JSONObject): List<FileTile> {
    fun tile(row: JSONObject, directory: Boolean): FileTile? {
        val target = runCatching { fromApi(at, row.text("path")) }.getOrNull() ?: return null
        return FileTile(target, row.label("name", "filename"), directory || row.optBoolean("is_dir"),
            row.optLong("size_bytes", row.optLong("size", -1)), row.label("modified_at"), row.optInt("item_count", -1))
    }
    return (data.rows("directories").mapNotNull { tile(it, true) } +
        data.rows("files").mapNotNull { tile(it, false) }).distinctBy { it.path }
}

private val textTypes = setOf("md", "markdown", "txt", "json", "yaml", "yml", "toml", "ini", "csv",
    "tsv", "py", "ts", "tsx", "js", "jsx", "css", "scss", "html", "xml", "sql", "sh", "bat", "rs", "kt")

internal fun normalizeText(content: String): String =
    content.removePrefix("\uFEFF").replace("\r\n", "\n")

internal fun parentFolder(path: String): String =
    path.trimEnd('/', '\\').substringBeforeLast(if (path.contains('\\')) '\\' else '/', "")

internal fun fileEndpoint(project: String?) =
    if (project == null) "/api/explorer" else "/api/projects/" + segment(project) + "/files"

internal fun fileKey(project: String?, path: String): String =
    "files.edit." + sha256((fileEndpoint(project) + "\u0000" + path).toByteArray())

internal suspend fun readFile(client: MobileClient, project: String?, path: String, cache: Boolean): JsonReply {
    val result = client.get(fileEndpoint(project) + "/content", mapOf("path" to path), cache = cache)
    if (result.obj().opt("success") == false || result.obj().opt("content") !is String) throw ProtocolError()
    return result
}

private val contentVersion = Regex("[a-f0-9]{64}")

internal fun editableVersion(file: JSONObject): String? =
    file.optString("etag").takeIf {
        file.optBoolean("editable") && !file.optBoolean("converted") && !file.optBoolean("truncated") &&
            contentVersion.matches(it)
    }

internal fun fileEditPayload(path: String, current: JSONObject, before: String, draft: String, etag: String): JSONObject {
    if (editableVersion(current) != etag || current.text("content") != before) throw RequestError(409)
    // Send Unicode and the original byte digest. The storage owner retains
    // the source encoding, BOM and line endings while publishing atomically.
    return JSONObject().put("path", path).put("content", draft).put("etag", etag)
}

/** One conditional write. Returns what the server holds afterwards, the base for the next edit. */
internal suspend fun writeFile(
    client: MobileClient, project: String?, path: String, before: String, draft: String, etag: String,
): FileBase {
    val current = readFile(client, project, path, false).obj()
    if (normalizeText(current.text("content")) == normalizeText(draft)) {
        return FileBase(current.text("content"), editableVersion(current))
    }
    val body = fileEditPayload(path, current, before, draft, etag)
    val url = if (project == null) "/api/explorer/save" else fileEndpoint(project) + "/content"
    val result = client.send("PUT", url, body)
    if (result.obj().opt("success") != true || !contentVersion.matches(result.obj().optString("etag"))) {
        throw ProtocolError()
    }
    // Read the published bytes back, which also renews the copy used while offline.
    val fresh = readFile(client, project, path, true)
    if (fresh.offline || normalizeText(fresh.obj().text("content")) != normalizeText(draft)) throw ProtocolError()
    return FileBase(fresh.obj().text("content"), editableVersion(fresh.obj()))
}

private enum class FilePanel { Path, Order, Folder, TextFile, RenameFolder }

/**
 * File tab view mode. The default is the list form; only an explicit toggle
 * to grid is remembered. The v2 key is the one-time migration: installs that
 * only have the old grid default (no v2 value) start in list form once, and
 * later explicit choices are respected.
 */
internal const val FILE_VIEW_KEY = "files.viewMode.v2"
internal fun fileGridDefault(saved: JSONObject?): Boolean = saved?.opt("grid") as? Boolean ?: false

internal class FileOptions {
    val search = mutableStateOf("")
    val searching = mutableStateOf(false)
}

@Composable
internal fun FilesScreen(client: AuthenticatedClient, route: String) {
    val links = LocalWorkLinks.current
    val work = links.store
    val tabs = fileSections(work != null)
    val selected = route.takeIf { it in tabs } ?: "filer"
    SectionTabs(selected, tabs, links.open)
    when (selected) {
        "filer/photos" -> return com.aoitalk.mobile.docs.Photos(client) { links.open("docs/$it/personal") }
        "filer/made" -> return MadeShelf(requireNotNull(work), links.open)
    }
    val screens = LocalFilesState.current ?: remember(client) { WorkspaceScreenState() }
    val selectedProject by client.projectId.collectAsStateWithLifecycle()
    val project = selectedProject
    // The authenticated client survives configuration changes. Never restore another
    // account's file address from the Activity's saved-instance bundle.
    val restored = remember(client, project) { client.files.position?.takeIf { it.project == project } }
    var shared by remember(client, project) { mutableStateOf(restored?.shared ?: (project != null)) }
    var device by remember(client) { mutableStateOf(restored?.device ?: true) }
    val source = project.takeIf { shared }
    val nav = remember(client, source) { FileNavigation(source, client.userId, client.role == "admin") }
    val permissionRevision by client.permissionRevision.collectAsStateWithLifecycle()
    val permission = permissionRevision
    val online by client.online.collectAsStateWithLifecycle()
    var projects by remember(client, permission) { mutableStateOf(emptyList<JSONObject>()) }
    val projectAction = rememberAction(client, permission)
    LaunchedEffect(client, permission, online, project, device) {
        if (device) return@LaunchedEffect
        if (project == null || projects.any { it.stringOrNull("id") == project }) {
            return@LaunchedEffect
        }
        projectAction.run {
            projects = client.get("/api/projects", cache = true).obj().getJSONArray("projects").objects()
        }
    }
    val currentProject = remember(projects, project) { project?.let { id -> projects.find { it.stringOrNull("id") == id } } }
    val currentProjectName = currentProject?.stringOrNull("name")
    var current by remember(client, source) {
        mutableStateOf(client.files.position?.takeIf { it.project == project && it.shared == shared }?.directory ?: nav.home)
    }
    val at = current.takeIf(nav::accepts) ?: nav.home
    val owner = nav.owner(at)
    val path = nav.apiPath(at)
    val endpoint = fileEndpoint(owner)
    val previous = remember(client, source, at, device) {
        client.files.position?.takeIf {
            it.project == project && it.shared == shared && it.directory == at && it.device == device
        }
    }
    var file by remember(client, source, at, device) { mutableStateOf(previous?.openFile) }
    val options = screens.fileOptions.state(listOf(project, source, at, permission, device)) { FileOptions() }
    var search by options.search
    var folder by rememberSaveable(client.scope, source, at) { mutableStateOf("") }
    var renamePath by rememberSaveable(client.scope, source, at, permission, device) { mutableStateOf("") }
    var panel by rememberSaveable(client.scope, source, at, permission, device) { mutableStateOf<FilePanel?>(null) }
    val editing = panel != null && panel != FilePanel.Order
    var bookmarks by remember(client.scope, source, at, permission) { mutableStateOf(false) }
    var order by screens.fileOrder
    var grid by screens.fileGrid
    var gridChosen by screens.fileGridChosen
    val fileScope = rememberCoroutineScope()
    LaunchedEffect(client) {
        if (gridChosen) return@LaunchedEffect
        val saved = runCatching { client.readLocal(FILE_VIEW_KEY) }.getOrNull()
        if (!gridChosen) grid = fileGridDefault(saved)
        if (saved == null) runCatching {
            client.writeLocal(FILE_VIEW_KEY, JSONObject().put("grid", false))
        }
    }
    fun toggleGrid() {
        grid = !grid
        gridChosen = true
        val value = grid
        fileScope.launch {
            runCatching { client.writeLocal(FILE_VIEW_KEY, JSONObject().put("grid", value)) }
        }
    }
    var searching by options.searching
    var selection by remember(client, source, at, permission, device) {
        mutableStateOf(previous?.takeIf { it.permission == permission }?.selection.orEmpty())
    }
    SideEffect {
        client.files.position = FilePosition(project, shared, device, at, file, selection, permission)
    }
    var clip by remember(client, source, owner, permission, device) { mutableStateOf<FileTransfer?>(null) }
    var deleting by remember(client, source, at, permission, device) { mutableStateOf(emptyList<FileTile>()) }
    val context = LocalContext.current
    val uploadKey = fileKey(owner, path)
    val screenAction = rememberAction(client, source, at)
    val state = client.files.uploadAction(uploadKey) ?: screenAction
    var location by rememberSaveable(client.scope, source, at) { mutableStateOf(at) }
    val history = remember(client, source, permission) { mutableStateListOf<String>() }
    val forward = remember(client, source, permission) { mutableStateListOf<String>() }
    var confirmed by remember(client, source, permission) { mutableStateOf<Pair<String, JsonReply>?>(null) }
    var parent by remember(client, source, at, permission, state.revision) { mutableStateOf<String?>(null) }
    var fresh by remember(client, source, at, permission, state.revision) { mutableStateOf(false) }
    // A failed ACL check itself bumps the revision. Do not loop by issuing
    // the same rejected request in response to its own permission error.
    val loadedRevision = remember(client, source, at, state.revision) { permission }
    val revoked = loadedRevision != permission
    var access by remember(client, owner, permission) { mutableStateOf<FileAccess?>(null) }
    LaunchedEffect(client, owner, loadedRevision, online, device) {
        if (!device && owner != null && !revoked) {
            access = try {
                val permissions = client.get("/api/projects/" + segment(owner) + "/storage-path", cache = true)
                fileAccess(permissions.obj().optJSONObject("permissions"), permissions.offline)
            } catch (cancel: kotlinx.coroutines.CancellationException) {
                throw cancel
            } catch (_: Exception) {
                FileAccess(false, false, stale = true)
            }
        }
    }
    val rights = when {
        revoked -> null
        owner == null -> FileAccess(nav.writeAllowed(at), nav.writeAllowed(at), stale = false)
        else -> access
    }
    val allowMutation = fresh && online && rights?.write == true && !rights.stale && !state.busy
    suspend fun listing(destination: String): JsonReply {
        if (!nav.accepts(destination)) throw RequestError(403)
        val target = nav.owner(destination)
        val url = fileEndpoint(target) + if (target == null) "/list" else ""
        val reply = client.get(url, mapOf("path" to nav.apiPath(destination)), cache = true)
        val data = reply.obj()
        if (data.opt("success") == false || !data.has("directories") && !data.has("files")) throw ProtocolError()
        return reply
    }
    fun go(destination: String, step: Int = 0, fromField: Boolean = false) {
        state.run {
            val requested = if (fromField) nav.direct(at, destination) else destination
            val generation = client.permissionRevision.value
            val reply = listing(requested)
            if (client.permissionRevision.value != generation || client.projectId.value != project) return@run
            val raw = (reply.obj().opt("current_path") as? String) ?: (reply.obj().opt("path") as? String)
            val canonical = raw?.let { nav.fromApi(requested, it) } ?: requested
            if (nav.owner(requested) != nav.owner(canonical)) throw ProtocolError()
            if (canonical != at) {
                when (step) {
                    -1 -> { history.removeAt(history.lastIndex); forward.add(at) }
                    1 -> { forward.removeAt(forward.lastIndex); history.add(at) }
                    else -> { history.add(at); forward.clear() }
                }
                confirmed = canonical to reply
                current = canonical
            } else {
                confirmed = at to reply
                state.refresh()
            }
            panel = null
        }
    }
    var uploadTarget by rememberSaveable(client.scope, source) { mutableStateOf<String?>(null) }
    val selectFile = rememberLauncherForActivityResult(ActivityResultContracts.OpenMultipleDocuments()) { uris ->
        val intended = uploadTarget
        uploadTarget = null
        if (uris.isNotEmpty() && (intended != at || !allowMutation || device)) {
            state.message = "保存先を確認できません。もう一度ファイルを選択してください。"
        } else if (uris.isNotEmpty()) client.files.upload(uploadKey, state) {
            var completed = 0
            try {
                for (uri in uris.distinct()) {
                    if (client.projectId.value != project || client.permissionRevision.value != permission)
                        throw RequestError(409)
                    val result = client.upload("$endpoint/upload", uri, "file",
                        query = mapOf("path" to path, "overwrite" to "false"))
                    if (result.obj().opt("success") == false) throw ProtocolError()
                    completed++
                }
                state.message = "${completed}件をアップロードしました。"
            } catch (cancel: kotlinx.coroutines.CancellationException) {
                throw cancel
            } catch (failure: Exception) {
                state.message = "${completed}件保存済み。次のファイルで停止しました。" + failureMessage(failure)
            }
        }
    }
    // Only Android 9 needs a permission to write into the public Downloads folder.
    var afterStoragePermission by remember(client, source, at) { mutableStateOf<(() -> Unit)?>(null) }
    val storagePermission = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { granted ->
        val resume = afterStoragePermission
        afterStoragePermission = null
        if (granted) resume?.invoke() else state.message = "ダウンロードフォルダへ保存する権限が許可されていません。"
    }
    fun withStorage(work: () -> Unit) {
        if (PublicDownloads.needsLegacyPermission && androidx.core.content.ContextCompat.checkSelfPermission(
                context, android.Manifest.permission.WRITE_EXTERNAL_STORAGE) != android.content.pm.PackageManager.PERMISSION_GRANTED) {
            afterStoragePermission = work
            storagePermission.launch(android.Manifest.permission.WRITE_EXTERNAL_STORAGE)
        } else work()
    }
    // A save that ended in the background changes sizes and dates in the listing.
    val delivered = client.files.delivered
    val deliveredBefore = remember(client) { intArrayOf(delivered) }
    LaunchedEffect(delivered, file == null) {
        if (file == null && delivered != deliveredBefore[0]) {
            deliveredBefore[0] = delivered
            state.revision++
        }
    }
    LaunchedEffect(client, online) { client.files.recall() }
    file?.let { opened ->
        fun leaveFile() {
            file = null
            client.files.position = client.files.position?.copy(openFile = null)
        }
        val fileRights = rights.takeIf { owner != null || nav.mutableEntry(opened) }
        OpenFile(client, owner, opened, fileRights, nav, ::withStorage, ::leaveFile,
            renamed = { file = it; state.refresh() }) { leaveFile(); state.refresh() }
        return
    }
    if (bookmarks && !device && file == null) {
        FileBookmarks(client, nav, at, { bookmarks = false }) { target, directory ->
            bookmarks = false
            if (directory) go(target)
            else if (nav.owner(target) == owner) file = nav.apiPath(target)
            else state.message = "対応するプロジェクト領域に切り替えてください。"
        }
    }
    val allowDelete = fresh && online && rights?.delete == true && !rights.stale && !state.busy
    fun canChange(entry: FileTile) = if (entry.directory) nav.mutableFolder(entry.path)
        else nav.mutableEntry(entry.path)
    fun canPaste(entry: FileTile, move: Boolean) = nav.acceptsChild(at, entry.name) &&
        (!move || !entry.directory || nav.mutableFolder(if (at.isEmpty()) entry.name else "$at/${entry.name}"))
    suspend fun pendingUnder(directory: String): Boolean {
        client.files.resume()
        val pending = client.files.hasUnsentUnder(directory)
        if (client.projectId.value != project || client.permissionRevision.value != permission) throw RequestError(409)
        return pending
    }
    fun transfer(value: FileTransfer) {
        clip = value
        selection = emptySet()
    }
    fun submit(items: List<FileTile>, operation: String) {
        if (items.isEmpty() || state.busy) return
        val destructive = operation != "copy"
        if (destructive && (!allowDelete || !items.all(::canChange))) return
        if (operation != "delete" && !allowMutation) return
        if (operation != "delete" && items.any { !canPaste(it, operation == "move") }) return
        state.run {
            var completed = 0
            try {
                for (entry in items) {
                    if (client.projectId.value != project || client.permissionRevision.value != permission ||
                        !nav.accepts(entry.path) || nav.owner(entry.path) != owner) throw RequestError(409)
                    val original = nav.apiPath(entry.path)
                    if (destructive) {
                        if (client.files.unsent(fileKey(owner, original)) || entry.directory && pendingUnder(original)) {
                            state.refresh("「${entry.name}」にサーバーへ送れていない変更があるため止めました（完了 $completed 件）。")
                            return@run
                        }
                    }
                    val result = if (operation == "delete") {
                        val delete = if (owner == null) "$endpoint/delete" else endpoint
                        client.send("DELETE", delete, query = mapOf("path" to original))
                    } else {
                        client.send("POST", "$endpoint/$operation", JSONObject().put("src", original).put("dest", path))
                    }
                    if (result.obj().opt("success") == false) throw ProtocolError()
                    completed++
                    if (operation == "move") clip = items.drop(completed).takeIf { it.isNotEmpty() }?.let { FileTransfer(it, true) }
                }
                state.refresh("${completed}件を処理しました。")
            } catch (cancel: kotlinx.coroutines.CancellationException) {
                throw cancel
            } catch (failure: Exception) {
                state.refresh("$completed 件完了。次の項目で停止しました。" + failureMessage(failure))
            } finally {
                selection = emptySet()
            }
        }
    }
    fun download(items: List<FileTile>) {
        if (items.isEmpty() || state.busy || !online || device) return
        withStorage { state.run {
            val saved = mutableListOf<SavedDownload>()
            val failed = mutableListOf<Pair<String, String>>()
            try {
                for ((index, entry) in items.withIndex()) {
                    if (client.projectId.value != project || client.permissionRevision.value != permission ||
                        !nav.accepts(entry.path) || nav.owner(entry.path) != owner) throw RequestError(409)
                    state.message = "ダウンロード中（${index + 1}/${items.size}）: ${entry.name}"
                    // A folder is exported by the server as one ZIP; a file keeps its own name.
                    val requested = if (entry.directory) entry.name + ".zip" else entry.name
                    try {
                        val actual = PublicDownloads.save(context, client, "$endpoint/download",
                            mapOf("path" to nav.apiPath(entry.path)), requested)
                        saved += SavedDownload(downloadFileName(requested), actual)
                    } catch (cancel: kotlinx.coroutines.CancellationException) {
                        throw cancel
                    } catch (failure: RequestError) {
                        if (failure.status == 401 || failure.status == 409) throw failure
                        failed += entry.name to failureMessage(failure)
                    } catch (failure: java.io.IOException) {
                        failed += entry.name to failureMessage(failure)
                    } catch (failure: ProtocolError) {
                        failed += entry.name to failureMessage(failure)
                    }
                }
                state.message = downloadSummary(saved, failed, items.count { it.directory })
                selection = emptySet()
            } catch (cancel: kotlinx.coroutines.CancellationException) {
                throw cancel
            } catch (failure: Exception) {
                state.message = downloadSummary(saved, failed, items.count { it.directory }) +
                    " 残りの項目は保存していません。" + failureMessage(failure)
            }
        } }
    }
    deleting.takeIf { it.isNotEmpty() }?.let { targets ->
        Confirm(
            (if (targets.size == 1) "「${targets.first().name}」を削除しますか？" else "${targets.size}件を削除しますか？") +
                if (targets.any { it.directory }) " フォルダー内の項目も削除されます。" else "",
            "削除", { deleting = emptyList() },
        ) { submit(targets, "delete") }
    }
    BackHandler(!device && (state.busy || panel != null || history.isNotEmpty() || selection.isNotEmpty() || searching)) {
        when {
            state.busy -> Unit
            panel != null -> panel = null
            selection.isNotEmpty() -> selection = emptySet()
            searching -> { searching = false; search = "" }
            else -> go(history.last(), -1)
        }
    }
    Column(Modifier.fillMaxSize()) {
        if (device) {
            LocalFiles(client) { device = false }
            return@Column
        }
        val navigate = !state.busy && !editing
        val canOpenPath = !state.busy && (!editing || panel == FilePanel.Path)
        FileSourceBar(
            device = false,
            project = source != null,
            hasProject = project != null,
            enabled = navigate && selection.isEmpty(),
        ) { target ->
            device = target == "device"
            if (target == "personal") shared = false
            else if (target == "project") shared = project != null
        }
        if (selection.isEmpty()) {
            FileToolbar(at, fileDisplayPath(at, nav.home, source != null, projectName = currentProjectName), grid, ::toggleGrid,
                back = if (!navigate || history.isEmpty()) null else { { go(history.last(), -1) } },
                up = parent?.takeIf { navigate }?.let { target -> { go(target) } },
                home = if (!navigate || at == nav.home) null else { { go(nav.home) } },
                create = listOf(
                    FileCommand("新しいテキストファイル", allowMutation && !editing) { folder = ""; panel = FilePanel.TextFile },
                    FileCommand("新しいフォルダー", allowMutation && !editing) { folder = ""; panel = FilePanel.Folder },
                    FileCommand("アップロード", allowMutation && !editing) { uploadTarget = at; selectFile.launch(arrayOf("*/*")) },
                ),
                actions = listOf(
                    FileCommand(if (searching) "検索を閉じる" else "検索", navigate,
                        icon = FileIcons.Search, active = searching) {
                        panel = null; searching = !searching; search = ""
                    },
                    FileCommand("ブックマーク", navigate, icon = FileIcons.Bookmark) {
                        panel = null; bookmarks = true
                    },
                    FileCommand("並び順", navigate, icon = FileIcons.Sort,
                        active = panel == FilePanel.Order || order != "default") {
                        panel = if (panel == FilePanel.Order) null else FilePanel.Order
                    },
                    FileCommand("進む", navigate && forward.isNotEmpty(), icon = FileIcons.Forward) {
                        go(forward.last(), 1)
                    },
                ),
                openPathEnabled = canOpenPath,
                pathOpen = panel == FilePanel.Path,
            ) {
                if (panel == FilePanel.Path) panel = null
                else if (navigate) { location = at; panel = FilePanel.Path }
            }
            when (panel) {
                FilePanel.Order -> FileOrderChoices(
                    current = order, choose = { order = it; panel = null }, close = { panel = null },
                )
                FilePanel.Path -> InlineFileField(
                    "フォルダのパス", location, { location = it }, "移動",
                    enabled = true, busy = state.busy, cancel = { panel = null },
                ) { go(location, fromField = true) }
                FilePanel.RenameFolder -> {
                    val next = fileEntryName(folder)
                    InlineFileField(
                        "新しいフォルダー名", folder, { folder = it }, "変更",
                        enabled = allowMutation && nav.mutableFolder(renamePath) &&
                            next != null && next != renamePath.substringAfterLast('/') && nav.acceptsChild(at, next),
                        busy = state.busy, cancel = { panel = null },
                    ) {
                        state.run {
                            if (client.projectId.value != project || client.permissionRevision.value != permission ||
                                parentFolder(renamePath) != at) throw RequestError(409)
                            if (pendingUnder(renamePath)) {
                                state.message = "フォルダー内に、サーバーへ送れていない変更があります。"
                                return@run
                            }
                            val body = JSONObject().put("path", renamePath).put("new_name", requireNotNull(next))
                            check(client.send("POST", "$endpoint/rename", body).obj().opt("success") != false)
                            panel = null
                            state.refresh()
                        }
                    }
                }
                FilePanel.Folder, FilePanel.TextFile -> {
                    val newText = panel == FilePanel.TextFile
                    val name = fileEntryName(folder, newText)
                    InlineFileField(
                        if (newText) "ファイル名" else "フォルダ名",
                        folder, { folder = it }, "作成",
                        enabled = allowMutation && name != null && nav.acceptsChild(at, name),
                        busy = state.busy, cancel = { panel = null },
                    ) {
                        state.run {
                            val child = requireNotNull(name)
                            if (newText) {
                                client.createBlankFile(owner, path, child)
                                file = listOf(path, child).filter { it.isNotEmpty() }.joinToString("/")
                            } else {
                                val sub = if (owner == null) "mkdir" else "folders"
                                val result = client.send("POST", "$endpoint/$sub",
                                    JSONObject().put("path", path).put("name", child))
                                check(result.obj().opt("success") != false)
                            }
                            folder = ""
                            panel = null
                            state.refresh()
                        }
                    }
                }
                null -> Unit
            }
            if (!editing) clip?.let { value ->
                Row(verticalAlignment = androidx.compose.ui.Alignment.CenterVertically) {
                    Text("${value.entries.size}件を" + if (value.move) "移動" else "コピー", Modifier.weight(1f))
                    TextButton({ submit(value.entries, if (value.move) "move" else "copy") },
                        enabled = allowMutation && (!value.move || allowDelete) && value.accepts(at) &&
                            value.entries.all { canPaste(it, value.move) }) { Text("貼り付け") }
                    TextButton({ clip = null }, enabled = !state.busy) { Text("取消") }
                }
            }
        }
        if (owner != null && rights != null && (!rights.write || rights.stale)) {
            Notice(if (rights.stale) "現在の書込権限を確認できません。" else "このプロジェクトは読み取り専用です。")
        }
        client.files.held.values.filter { it.project == owner && it.reason != FileHold.Offline }.forEach { stuck ->
            FileStrip(stuck.path.substringAfterLast('/') +
                if (stuck.reason == FileHold.Conflict) "　ほかでも変更されています" else "　保存できていません") {
                StripAction("開く", !state.busy) { file = stuck.path }
            }
        }
        ActionStatus(state)
        if (revoked) {
            Notice("アクセス権が変わりました。更新して現在の状態を確認してください。")
            return@Column
        }
        val pull = rememberPullState()
        TabLoad(client, screens.files, listOf(project, source, at, owner), state.revision,
            "ファイルを読み込み中…", onFetchingChange = pull::loadBusy, fetch = {
            val path = at
            val reply = confirmed?.takeIf { it.first == path }?.second?.also { confirmed = null } ?: listing(path)
            withContext(Dispatchers.Default) { reply to nav.tiles(path, reply.obj()) }
        }) { (result, entries), currentListing ->
            val data = result.obj()
            LaunchedEffect(data, currentListing) {
                parent = nav.parent(at, data)
                fresh = currentListing && !result.offline
            }
            OfflineHint(result.offline)
            Reveal(searching && selection.isEmpty() && !editing) {
                TextFieldLine("このフォルダ内を検索", search, { search = it })
            }
            val visible = remember(entries, search, order) { displayedFiles(entries, search, order) }
            fun open(entry: FileTile) {
                if (navigate) {
                    if (entry.directory) go(entry.path)
                    else if (nav.owner(entry.path) == owner) file = nav.apiPath(entry.path)
                }
            }
            fun choose(entry: FileTile) {
                if (navigate) {
                    panel = null
                    selection = if (entry.path in selection) selection - entry.path else selection + entry.path
                }
            }
            if (selection.isNotEmpty()) {
                val chosen = visible.filter { it.path in selection }
                val mutable = chosen.isNotEmpty() && chosen.all(::canChange)
                FileSelectionBar(chosen.size, { selection = emptySet() }, { selection = visible.map { it.path }.toSet() },
                    copy = if (allowMutation) { { transfer(FileTransfer(chosen, false)) } } else null,
                    move = if (allowMutation && mutable && allowDelete) { { transfer(FileTransfer(chosen, true)) } } else null,
                    delete = if (mutable && allowDelete) { { deleting = chosen } } else null,
                    download = if (chosen.isNotEmpty() && fresh && online && !state.busy) { { download(chosen) } } else null)
            }
            Box(Modifier.fillMaxSize()) {
            FileTiles(visible, grid, client.takeIf { fresh && online }, selection, ::choose,
                scrollScope = listOf(source, at, permission, grid, order, search),
                pull = pull.takeIf { selection.isEmpty() && !editing },
                onPullRefresh = {
                    if (pull.start()) state.refresh()
                }, note = { entry ->
                    if (entry.directory || client.files.held.isEmpty()) null
                    else if (client.files.held[fileKey(owner, nav.apiPath(entry.path))] != null) "未送信" else null
                }, commands = { entry ->
                if (editing) emptyList() else buildList {
                    add(FileCommand("開く", !state.busy) { open(entry) })
                    add(FileCommand("パスをコピー") { copyFilePath(context, entry.path) })
                    add(FileCommand("選択", !state.busy) { choose(entry) })
                    add(FileCommand("コピー", allowMutation) { transfer(FileTransfer(listOf(entry), false)) })
                    if (canChange(entry)) {
                        if (entry.directory) add(FileCommand("名前を変更", allowMutation) {
                            renamePath = entry.path
                            folder = entry.name
                            panel = FilePanel.RenameFolder
                        })
                        add(FileCommand("移動", allowMutation && allowDelete) { transfer(FileTransfer(listOf(entry), true)) })
                        add(FileCommand("削除", allowDelete) { deleting = listOf(entry) })
                    }
                }
            }, open = ::open)
            if (visible.isEmpty()) {
                Box(Modifier.fillMaxWidth().padding(top = 24.dp),
                    contentAlignment = androidx.compose.ui.Alignment.TopCenter) {
                    Notice(if (entries.isEmpty()) "このフォルダは空です。" else "一致するファイルがありません。")
                }
            }
            }
        }
    }
}

/** Enough to follow a tap on a file: one bar of icons and the content. Text saves itself. */
@Composable
private fun OpenFile(
    client: AuthenticatedClient, project: String?, path: String, access: FileAccess?, nav: FileNavigation,
    withStorage: (() -> Unit) -> Unit, close: () -> Unit, renamed: (String) -> Unit, changed: () -> Unit,
) {
    val files = client.files
    val state = rememberAction(path)
    val context = LocalContext.current
    val endpoint = fileEndpoint(project)
    val key = fileKey(project, path)
    val name = path.substringAfterLast('/').substringAfterLast('\\')
    val kind = fileMediaKind(name)
    val written = kind == null && name.substringAfterLast('.').lowercase() in textTypes
    val online by client.online.collectAsStateWithLifecycle()
    var renaming by rememberSaveable(key) { mutableStateOf(false) }
    var removing by remember(key) { mutableStateOf(false) }
    var downloading by remember(key) { mutableStateOf(false) }
    val document = if (written) files.documents[key] else null
    val denied = access != null && !access.write && !access.stale
    val focus = androidx.compose.ui.platform.LocalFocusManager.current
    fun back() {
        if (state.busy) return
        if (renaming) { renaming = false; return }
        focus.clearFocus()
        document?.let { it.closing = true; files.save(it) }
        close()
    }
    fun download() = withStorage {
        state.run {
            downloading = true
            try {
                document?.let { files.commit(it) }
                val actual = PublicDownloads.save(context, client, "$endpoint/download", mapOf("path" to path), name)
                android.widget.Toast.makeText(context,
                    downloadSummary(listOf(SavedDownload(downloadFileName(name), actual)), emptyList(), 0),
                    android.widget.Toast.LENGTH_LONG).show()
            } finally {
                downloading = false
            }
        }
    }
    BackHandler { back() }
    WorkspaceHeaderActions(emptyList(), hideHeader = true)
    val mayRename = access?.write == true && !access.stale && online && !state.busy
    val mayDelete = access?.delete == true && !access.stale && online && !state.busy
    if (removing) Confirm("「$name」を削除しますか？", "削除", { removing = false }) {
        state.run {
            val delete = if (project == null) "$endpoint/delete" else endpoint
            val result = client.send("DELETE", delete, query = mapOf("path" to path))
            check(result.obj().opt("success") != false)
            files.drop(key)
            changed()
        }
    }
    Column(Modifier.fillMaxSize()) {
        if (renaming) FileNameBar(name, accepts = { next ->
            mayRename && fileEntryName(next) == next && next != name &&
                (project != null || nav.acceptsChild(parentFolder(path), next))
        }, cancel = { renaming = false }) { next ->
            state.run {
                if (files.unsent(key)) {
                    state.message = "サーバーへ送れていない変更があるため、名前を変えられません。"
                    return@run
                }
                val data = JSONObject().put("path", path).put("new_name", next)
                if (client.send("POST", "$endpoint/rename", data).obj().opt("success") == false) throw ProtocolError()
                files.drop(key)
                renamed(path.dropLast(name.length) + next)
            }
        } else FileBar(name, ::back, rename = if (mayRename) { { renaming = true } } else null) {
            if (document != null) {
                UndoIcons(document.input)
                if (files.held[key]?.reason == FileHold.Offline)
                    StateIcon("オフライン・保存待ち") { Mark("offline") }
                if (denied || document.readOnly) StateIcon("読み取り専用") { FileGlyph(FileIcons.Lock) }
            }
            if (downloading) Box(Modifier.size(40.dp), contentAlignment = androidx.compose.ui.Alignment.Center) {
                CircularProgressIndicator(Modifier.size(20.dp), strokeWidth = 2.dp)
            } else FileIcon("端末に保存", FileIcons.Download, online && !state.busy) { download() }
            FileMenu("その他の操作", listOf(
                FileCommand("名前を変更", mayRename) { renaming = true },
                FileCommand("削除", mayDelete) { removing = true },
            ))
        }
        if (state.busy && !downloading) LinearProgressIndicator(Modifier.fillMaxWidth())
        state.message?.let { text ->
            FileStrip(text) { FileIcon("閉じる", FileIcons.Close) { state.message = null } }
        }
        // Pictures and videos play in the app through the same authenticated download route.
        if (kind != null) {
            FileMediaViewer(client, endpoint, path, name, kind, Modifier.weight(1f))
        } else if (!written) {
            Box(Modifier.weight(1f).fillMaxWidth(), contentAlignment = androidx.compose.ui.Alignment.Center) {
                Text("この形式は表示できません", color = MaterialTheme.colorScheme.onSurfaceVariant)
            }
        } else if (document == null) {
            Load(key, fetch = { files.open(project, path) }) {}
        } else {
            FileDocumentView(files, document, denied, state)
        }
    }
}
