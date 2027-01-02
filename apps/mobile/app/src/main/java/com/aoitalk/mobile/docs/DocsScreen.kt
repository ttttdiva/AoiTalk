package com.aoitalk.mobile.docs

import androidx.activity.compose.BackHandler
import androidx.lifecycle.viewmodel.compose.viewModel
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.LazyListState
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.withFrameNanos
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.aoitalk.mobile.*
import kotlinx.coroutines.delay
import org.json.JSONObject

@Composable
fun DocsScreen(client: MobileClient, initialNode: String? = null, personal: Boolean = false) {
    val project by client.projectId.collectAsStateWithLifecycle()
    val space by client.spaceId.collectAsStateWithLifecycle()
    key(client.scope, project, space, initialNode) {
        DocsWorkspace(client, initialNode, project, space, personal)
    }
}

@Composable
internal fun Actions(content: @Composable RowScope.() -> Unit) {
    Row(Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()),
        verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(4.dp), content = content)
}

internal enum class Display { Page, Search, Apps, Tags }

internal class DocsOptions(initialNode: String?) {
    val selected = mutableStateOf(initialNode)
    val personal = mutableStateOf(false)
    /** The selected project has no Docs page, so the own library is shown instead. */
    val missing = mutableStateOf(false)
    val display = mutableStateOf(Display.Page)
    val tab = mutableStateOf("本文")
    val query = mutableStateOf("")
    val backTo = mutableStateOf<Display?>(null)
    val filterTag = mutableStateOf("")
    val history = DocsHistoryStack()
    val historyTop = mutableStateOf<DocsHistoryEntry?>(null)

    fun syncHistoryTop() {
        historyTop.value = history.peek()
    }
}

@Composable
private fun DocsWorkspace(client: MobileClient, initialNode: String?, scopeProject: String?, space: String?,
                          ownerPage: Boolean) {
    val online by client.online.collectAsStateWithLifecycle()
    val access by client.permissionRevision.collectAsStateWithLifecycle()
    val screens = LocalFilesState.current ?: remember(client) { WorkspaceScreenState() }
    val docsOptions = if (initialNode == null) {
        screens.docsOptions.state(listOf(scopeProject, space, access)) { DocsOptions(null) }
    } else remember(initialNode, access) { DocsOptions(initialNode).also { it.personal.value = ownerPage } }
    var selected by docsOptions.selected
    var personal by docsOptions.personal
    var missing by docsOptions.missing
    var display by docsOptions.display
    val project = scopeProject.takeUnless { personal }
    var tab by docsOptions.tab
    val action = rememberAction(client)
    var clip by remember { mutableStateOf(false) }
    var editing by remember { mutableStateOf<Editor?>(null) }
    var query by docsOptions.query
    var backTo by docsOptions.backTo
    val edits = viewModel<InlineEdits>(key = "docs:$client:$project:$access") { InlineEdits(client) }
    var branch by remember(selected, project, online, access, action.revision) { mutableStateOf<DocsBranch?>(null) }
    val rootScroll = rememberTabListState(LocalFilesState.current?.docsScroll, project, space, access)
    var filterTag by docsOptions.filterTag
    var tags by remember(project, access) { mutableStateOf<List<JSONObject>>(emptyList()) }
    val history = docsOptions.history
    fun currentPageTitle(originId: String): String? {
        val current = branch?.parent?.takeIf { it.id == originId } ?: return null
        return if (current.blank) "空行" else current.label(branch?.ancestors?.lastOrNull()?.str("system_key"))
    }
    fun show(id: String?, clearHistory: Boolean = false) {
        val fromOverlay = display != Display.Page
        if (fromOverlay) backTo = display
        if (clearHistory || fromOverlay) {
            history.clear()
            docsOptions.syncHistoryTop()
        }
        display = Display.Page
        selected = id
        tab = "本文"
        action.message = null
    }
    fun openRootPage(id: String) {
        show(id, clearHistory = true)
    }
    fun pushAndShow(id: String, fromReference: Boolean) {
        val origin = selected
        if (origin != null && origin != id) {
            history.push(
                originId = origin,
                targetId = id,
                tab = tab,
                title = currentPageTitle(origin),
                fromReference = fromReference,
            )
            docsOptions.syncHistoryTop()
        }
        show(id)
    }
    fun openFromPage(id: String) = pushAndShow(id, fromReference = false)
    fun follow(id: String) {
        if (selected == null || selected == id) return
        pushAndShow(id, fromReference = true)
    }
    fun openAncestor(id: String) {
        history.navigateToAncestor(id)
        docsOptions.syncHistoryTop()
        show(id)
    }
    fun back(parent: String?) {
        when {
            tab != "本文" -> tab = "本文"
            history.isNotEmpty() -> {
                val entry = history.pop() ?: return
                docsOptions.syncHistoryTop()
                display = Display.Page
                selected = entry.nodeId
                tab = entry.tab
                action.message = null
            }
            backTo != null -> {
                display = requireNotNull(backTo)
                backTo = null
                selected = null
            }
            else -> show(parent)
        }
    }

    val pageNode = branch?.parent
    val destination = pageNode?.takeIf { it.add && branch?.offline == false }
    val root = display == Display.Page && selected == null
    val detail = display == Display.Page && selected != null
    fun previous() {
        if (display != Display.Page) {
            display = Display.Page
            backTo = null
        } else back(branch?.ancestors?.lastOrNull()?.stringOrNull("id"))
    }
    fun home() {
        display = Display.Page
        backTo = null
        show(null, clearHistory = true)
    }
    fun search() {
        if (display == Display.Search) previous() else display = Display.Search
    }
    fun today() {
        val day = jstDay()
        action.run { show(client.openToday(day), clearHistory = true) }
    }
    val prior = branch?.ancestors?.lastOrNull()
    val topHistory = docsOptions.historyTop.value
    val caption = when {
        display == Display.Apps -> "Supertag"
        display == Display.Search -> "検索"
        display == Display.Tags -> "タグから探す"
        root -> if (project == null) "ページ一覧" else "プロジェクト"
        tab != "本文" -> tab
        topHistory != null -> if (topHistory.fromReference) "参照元に戻る" else (topHistory.title ?: "前のページ")
        backTo == Display.Search -> "検索結果"
        backTo == Display.Apps -> "Supertag"
        prior == null -> "ページ一覧"
        prior.str("system_key") == "project_information_root" -> "プロジェクト"
        else -> prior.str("title")
    }
    val options = buildList<Pair<String, () -> Unit>> {
        if (!root) add("ページ一覧" to ::home)
        if (detail && pageNode != null) {
            if (pageNode.edit) add("編集" to { editing = Editor("update", pageNode, offline = branch?.offline == true) })
            if (pageNode.move) add("移動" to { editing = Editor("move", pageNode, offline = branch?.offline == true) })
            if (pageNode.archive) add("削除" to { editing = Editor("delete", pageNode, offline = branch?.offline == true) })
        }
        if (project == null && display != Display.Apps) add("スーパータグ" to { display = Display.Apps })
        if (display != Display.Tags) add("タグから探す" to { display = Display.Tags })
        add((if (display == Display.Search) "Docs検索を閉じる" else "Docsを検索") to ::search)
        if (project == null && !action.busy) add("今日のページを開く" to ::today)
        if (scopeProject != null && !missing) add((if (personal) "選択中のプロジェクトへ" else "個人のDocsへ") to {
            personal = !personal
            query = ""
            filterTag = ""
            tags = emptyList()
            home()
        })
    }
    var field by remember(project, selected) { mutableStateOf<FieldSession?>(null) }
    val tagDraft = remember(project, selected, access) { mutableStateOf("") }
    var draftActive by remember(editing, field) { mutableStateOf(false) }
    WorkspaceHeaderActions(if (editing == null && field == null && !clip) options else emptyList(), dirty = draftActive)
    val session = field
    if (session != null) {
        FieldDialog(client, session, online && access == session.access, { draftActive = it }, { field = null }) {
            field = null
            action.refresh("属性を更新しました。")
        }
        return
    }
    val editor = editing
    if (editor == null || editor.action == "delete" || editor.action == "archive") Column(Modifier.fillMaxSize().padding(horizontal = 12.dp)) {
        BackHandler(!root) { previous() }
        if (!root) Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
            IconButton(::previous, Modifier.semantics { contentDescription = "戻る" }) { Mark("back") }
            Text(caption, Modifier.weight(1f), maxLines = 1, overflow = TextOverflow.Ellipsis,
                style = MaterialTheme.typography.titleSmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
            if (detail && pageNode != null) {
                if (!pageNode.edit && !pageNode.add) Text("閲覧のみ", style = MaterialTheme.typography.labelMedium,
                    color = MaterialTheme.colorScheme.onSurfaceVariant)
                DocButton("クリップ取り込み", DocIcon.Clip, !action.busy) { clip = true }
                DocMenu("プロパティ", DocIcon.Properties, listOf("本文", "属性", "参照", "履歴", "添付").map { name ->
                    name to { tab = name }
                })
            }
        }
        ActionStatus(action)
        if (missing && root) Notice("プロジェクトのDocsなし・個人のDocsを表示中")
        when (display) {
            Display.Tags -> {
                val pull = rememberPullState()
                var revision by remember(project, access) { mutableIntStateOf(0) }
                Load(project, access, revision, onFetchingChange = pull::loadBusy,
                    fetch = { client.browse(null, project) }) { page ->
                LaunchedEffect(page) { tags = page.tags }
                Column(Modifier.fillMaxSize()) {
                    OfflineHint(page.offline)
                    PullRefresh(pull, onRefresh = {
                        if (pull.start()) revision++
                    }, modifier = Modifier.weight(1f).fillMaxWidth()) {
                    LazyColumn {
                        if (page.tags.isEmpty()) item { Notice("表示できるタグはありません。") }
                        items(page.tags) { tag ->
                            val name = tag.text("name")
                            ItemRow("#$name") { query = ""; filterTag = name; display = Display.Search }
                        }
                    }
                    }
                }
                }
            }
            Display.Apps -> SupertagApps(client, ::openRootPage)
            Display.Search -> SearchScreen(client, project, tags, query, { query = it }, filterTag, { filterTag = it }, ::openRootPage)
            Display.Page -> {
                val pull = rememberPullState()
                PullRefresh(pull, onRefresh = {
                    if (pull.start()) {
                        if (missing) { missing = false; personal = false }
                        action.refresh()
                    }
                }, modifier = Modifier.fillMaxSize()) {
                key(selected, project) {
                val revision = remember(action.revision) { access }
                if (revision != access) {
                    Notice("アクセス権が変わりました。")
                    TextButton({ action.refresh() }) { Text("再取得") }
                } else {
                    val id = selected
                    val pageKey = id?.let { DocsPageKey(client.scope, project, it, access) }
                    val pageState = pageKey?.let { screens.docsPages.getOrPut(it) }
                    val pageSlot = pageState?.branchSlot ?: screens.docs
                    val pageIdentity = listOf(id, project, space)
                    val pageSlotKey = listOf(client.scope, revision, pageIdentity)
                    TabLoad(client, pageSlot, pageIdentity, action.revision, "ページを読み込み中…",
                        onFetchingChange = pull::loadBusy, fetch = {
                        var page = try { client.browse(id, project) } catch (failure: RequestError) {
                            if (id != null || project == null || failure.status != 404) throw failure
                            missing = true
                            personal = true
                            throw kotlinx.coroutines.CancellationException("The project has no Docs page")
                        }
                        // Restore the same viewport after opening a page beyond the first batch.
                        if (id == null) {
                            val last = (rootScroll.layoutInfo.visibleItemsInfo.lastOrNull()?.index
                                ?: rootScroll.firstVisibleItemIndex) - 1
                            while (page.nodes.size <= last) {
                                val cursor = page.next ?: break
                                val more = page.append(client.browse(null, project, cursor))
                                if (more.nodes.size <= page.nodes.size) break
                                page = more
                            }
                        } else {
                            val targetCount = pageSlot.read(pageSlotKey)?.nodes?.count { node ->
                                !node.localQueued && edits.existing(node.id)?.let {
                                    it.isLocalDraft || it.createQueued || it.base.localQueued
                                } != true
                            } ?: 0
                            while (page.nodes.size < targetCount) {
                                val cursor = page.next ?: break
                                val more = page.append(client.browse(id, project, cursor))
                                if (more.nodes.size <= page.nodes.size) break
                                page = more
                            }
                        }
                        page
                    }) { page, current ->
                        LaunchedEffect(page, current) {
                            if (id == null) tags = page.tags
                            branch = page.takeIf { current }
                        }
                        val node = page.parent
                        Column(Modifier.fillMaxSize()) {
                            OfflineHint(page.offline)
                            Box(Modifier.weight(1f).fillMaxWidth()) {
                                when {
                                    node == null || tab == "本文" -> Document(
                                        client = client,
                                        edits = edits,
                                        initial = page,
                                        project = project,
                                        space = space,
                                        access = access,
                                        knownTags = tags,
                                        rootScroll = rootScroll,
                                        pageState = pageState,
                                        pageCache = screens.docsPages,
                                        current = current,
                                        pages = pageSlot,
                                        show = ::openFromPage,
                                        openAncestor = ::openAncestor,
                                        edit = { editing = it },
                                    )
                                    tab == "参照" -> key(action.revision, online) { References(client, node, project, ::follow) }
                                    tab == "属性" -> key(action.revision, online) { Properties(client, node, !current || page.offline || !online, ::follow, tagDraft, { field = it }) { action.refresh(it) } }
                                    tab == "履歴" -> key(action.revision, online) { Revisions(client, node, project, { editing = it }) }
                                    else -> key(action.revision, online) { Attachments(client, node) }
                                }
                            }
                        }
                    }
                }
                }
                }
            }
        }
    }
    if (clip) ClipScreen(client, destination.takeIf { display == Display.Page }, { clip = false }) { id ->
        clip = false
        show(id)
        action.refresh()
    }
    if (editor != null) key(editor.id, editor.action) {
        EditDialog(client, editor, !online || editor.offline, project, { editing = null },
            { draftActive = it }, branch) { change, sent ->
            editing = null
            if (sent) {
                when (change.action) {
                    "delete", "archive" -> show(editor.node?.parent)
                    "create" -> if (editor.parent == null) show(change.id)
                }
                action.refresh(if (change.action == "delete" || change.action == "archive") "完全に削除しました。" else "保存しました。")
            } else {
                action.message = "端末に保存済み・同期待ち"
            }
        }
    }
}

@Composable
private fun SearchScreen(
    client: MobileClient,
    project: String?,
    tags: List<JSONObject>,
    query: String,
    change: (String) -> Unit,
    tag: String,
    selectTag: (String) -> Unit,
    show: (String) -> Unit,
) {
    var limit by remember(query, tag) { mutableIntStateOf(40) }
    val focus = remember { FocusRequester() }
    OutlinedTextField(query, change, Modifier.fillMaxWidth().focusRequester(focus),
        label = { Text("Docs を検索") }, singleLine = true,
        trailingIcon = {
            if (query.isNotEmpty()) TextButton({ change("") }) { Text("消去") }
        })
    LaunchedEffect(Unit) { if (tag.isEmpty()) focus.requestFocus() }
    if (tags.isNotEmpty()) {
        OptionPicker("タグ", tag, listOf("" to "すべて") + tags.map { it.text("name") to it.text("name") }, selectTag)
    }
    if (query.isBlank() && tag.isBlank()) return
    val results = LocalFilesState.current?.docsSearch ?: remember(client) { TabSlot<Results>() }
    val pull = rememberPullState()
    var revision by remember(project, query, tag) { mutableIntStateOf(0) }
    TabLoad(client, results, listOf(project, query, tag, limit), revision, "検索中…",
        onFetchingChange = pull::loadBusy, fetch = {
        delay(230)
        client.findDocs(query.trim(), project, limit, tag)
    }) { result, _ ->
        Column(Modifier.fillMaxSize()) {
            OfflineHint(result.offline)
            PullRefresh(pull, onRefresh = {
                if (pull.start()) revision++
            }, modifier = Modifier.weight(1f).fillMaxWidth()) {
            LazyColumn {
                if (result.items.isEmpty()) item { Notice("該当するページがありません。") }
                items(result.items, key = { it.text("id") }) { match ->
                    DocTarget(Node(match)) {
                        PageRow(match.text("title"), match.strings("tags").joinToString(" ・ "), match.str("parent_title")) {
                            show(match.text("id"))
                        }
                    }
                }
                if (result.more) item {
                    if (limit < 200) TextButton({ limit += 40 }) { Text("さらに表示") }
                    else Notice("上位200件を表示中")
                }
            }
            }
        }
    }
}

@Composable
private fun Document(
    client: MobileClient,
    edits: InlineEdits,
    initial: DocsBranch,
    project: String?,
    space: String?,
    access: Long,
    knownTags: List<JSONObject>,
    rootScroll: LazyListState,
    pageState: DocsPageState?,
    pageCache: DocsPageCache,
    current: Boolean,
    pages: TabSlot<DocsBranch>,
    show: (String) -> Unit,
    openAncestor: (String) -> Unit,
    edit: (Editor) -> Unit,
) {
    val action = rememberAction(initial)
    val online by client.online.collectAsStateWithLifecycle()
    val onlineState = rememberUpdatedState(online)
    val scope = rememberCoroutineScope()
    val pageCacheKey = remember(client.scope, project, access, initial.parent?.id) {
        initial.parent?.id?.let { DocsPageKey(client.scope, project, it, access) }
    }
    val controller = remember(client, edits, project, pageCacheKey, pages, pageState) {
        DocumentPageController(
            scope = scope,
            client = client,
            edits = edits,
            project = project,
            initial = initial,
            pages = pages,
            pageState = pageState,
            isOffline = { !onlineState.value },
        )
    }
    controller.syncInitial(initial)
    val page = controller.page
    val node = page.parent
    val tree = controller.tree
    val outline = controller.outline
    LaunchedEffect(controller, initial, current) {
        controller.refreshIfNeeded(initial, current)
    }
    val panelState = pageState?.panelState ?: remember(node?.id, project) { RecordPanelState() }
    val eagerRecordTable = remember(node, knownTags) { node != null && resolveEagerRecordTable(node, knownTags) }
    val mayHaveRecordTable = remember(node, knownTags, initial.nodes) {
        node != null && node.kind != "search" && initial.nodes.isNotEmpty() &&
            (eagerRecordTable || knownTags.isEmpty() || resolveRecordTableTarget(node, knownTags) != null)
    }
    val tagIdsKey = remember(knownTags) { knownTags.map { it.str("id") } }
    var recordTable by remember(pageCacheKey) { mutableStateOf(pageState?.recordTable) }
    var recordLoadingProgress by remember(pageCacheKey) { mutableStateOf<String?>(null) }
    var recordTableResolved by remember(pageCacheKey) {
        mutableStateOf(pageState?.recordTable != null || !mayHaveRecordTable)
    }
    LaunchedEffect(pageCacheKey, initial, tagIdsKey) {
        if (node != null && node.kind != "search" && initial.nodes.isNotEmpty()) {
            recordLoadingProgress = null
            try {
                val existingRowIds = recordTable?.rows?.mapTo(hashSetOf()) { it.node.id }.orEmpty()
                loadRecordTable(
                    client = client,
                    page = initial,
                    project = project,
                    knownTags = knownTags,
                    previousRowIds = existingRowIds,
                    onFailure = { fallback ->
                        val prev = recordTable
                        if (prev != null) {
                            val retained = retainRecordTableOnFailure(prev)
                            recordTable = retained
                            pageState?.recordTable = retained
                        } else {
                            recordTable = fallback
                            if (fallback != null) pageState?.recordTable = fallback
                        }
                        recordLoadingProgress = null
                    },
                    onUpdate = { next ->
                        if (next == null) {
                            recordTable = null
                            pageState?.recordTable = null
                            recordLoadingProgress = null
                            return@loadRecordTable
                        }
                        if (!next.loadingMore) {
                            recordTable = next
                            pageState?.recordTable = next
                            recordLoadingProgress = null
                            return@loadRecordTable
                        }
                        recordLoadingProgress = if (next.loadedCount > 0) {
                            "レコードを読み込み中 ${next.loadedCount}/${next.totalCount}…"
                        } else {
                            "レコードを読み込み中…"
                        }
                        recordTable = mergeRecordTableUpdate(recordTable, next)
                    },
                )
            } catch (cancelled: kotlinx.coroutines.CancellationException) {
                throw cancelled
            } catch (_: Exception) {
                val retained = retainRecordTableOnFailure(recordTable)
                recordTable = retained
                if (retained != null) pageState?.recordTable = retained
            } finally {
                recordTableResolved = true
                recordLoadingProgress = null
            }
        } else {
            recordTable = null
            pageState?.recordTable = null
            recordLoadingProgress = null
            recordTableResolved = true
        }
    }
    var benchmarkRuns by remember(pageCacheKey) {
        mutableStateOf(pageState?.benchmarkRuns.orEmpty())
    }
    val benchmarkDocIds = remember(recordTable) {
        val table = recordTable
        if (table != null && !table.loadingMore && table.target.appKey == BENCHMARK_APP_KEY) {
            table.rows.mapTo(linkedSetOf()) { it.node.id }
        } else {
            emptySet()
        }
    }
    LaunchedEffect(client, online, page.offline, benchmarkDocIds) {
        if (online && !page.offline && benchmarkDocIds.isNotEmpty()) {
            val loaded = loadBenchmarkRunsForDocs(client, online = true, docNodeIds = benchmarkDocIds)
            if (loaded.isNotEmpty()) {
                benchmarkRuns = loaded
                pageState?.benchmarkRuns = loaded
            }
        } else if (benchmarkDocIds.isEmpty() && recordTable == null) {
            benchmarkRuns = emptyMap()
        }
    }
    val runsByRunId = remember(benchmarkRuns) {
        benchmarkRuns.values.associateBy { it.runId }
    }
    val initialRecordSummary = remember(pageCacheKey) {
        if (node == null || node.kind == "search" || eagerRecordTable) null
        else pageState?.benchmarkRecord ?: pageCache.findBenchmarkRecord(client.scope, project, node.id, access)
    }
    var benchmarkRecordSummary by remember(pageCacheKey) { mutableStateOf(initialRecordSummary) }
    val shouldFetchRecordSummary = remember(node, eagerRecordTable, knownTags, initialRecordSummary) {
        shouldLoadBenchmarkRecordSummary(
            node = node,
            eagerRecordTable = eagerRecordTable,
            knownTags = knownTags,
            hasExistingSummary = initialRecordSummary != null,
        )
    }
    var recordSummaryResolved by remember(pageCacheKey, shouldFetchRecordSummary, initialRecordSummary) {
        mutableStateOf(!shouldFetchRecordSummary || initialRecordSummary != null)
    }
    LaunchedEffect(pageCacheKey, initial, eagerRecordTable, shouldFetchRecordSummary) {
        if (node == null || node.kind == "search" || eagerRecordTable) {
            benchmarkRecordSummary = null
            recordSummaryResolved = true
            return@LaunchedEffect
        }
        if (!shouldFetchRecordSummary) {
            recordSummaryResolved = true
            return@LaunchedEffect
        }
        try {
            val result = loadBenchmarkRecordSummary(client, node, page.offline)
            if (result.loaded) {
                benchmarkRecordSummary = result.summary
                pageState?.benchmarkRecord = result.summary
            }
        } finally {
            recordSummaryResolved = true
        }
    }
    val activeRecordSummary = benchmarkRecordSummary.takeIf { node != null && recordTable == null && !eagerRecordTable }
    val hiddenIds = recordTable?.hiddenIds.orEmpty()
    val rows = if (node == null || (eagerRecordTable && recordTable == null && !recordTableResolved)) emptyList() else remember(tree, page, hiddenIds) {
        derivedStateOf {
            val all = tree.rows(page)
            if (hiddenIds.isEmpty()) all else all.filterNot { it.node.id in hiddenIds }
        }
    }.value
    val focusRequesters = remember(tree) { mutableMapOf<String, FocusRequester>() }
    DisposableEffect(controller) {
        onDispose {
            controller.onDispose()
        }
    }
    val focusedRow = remember(outline.activeRowId, rows) {
        outline.activeRowId?.let { id -> rows.firstOrNull { !it.footer && it.node.id == id } }
    }
    val showOutlineBar = current && node != null && focusedRow != null &&
        !focusedRow.node.typed && (focusedRow.node.move || outline.isLocalDraft(focusedRow.node.id))
    val measurement = remember(node) {
        node != null && Regex("""\[\d{14}-[0-9a-f]{8}]$""").containsMatchIn(node.title)
    }
    val scroll = if (node == null) {
        rootScroll
    } else {
        rememberTabListState(pageState?.scroll, client.scope, project, space, access, node.id)
    }
    LaunchedEffect(outline.pendingFocusId, outline.focusTick) {
        val targetId = outline.pendingFocusId ?: return@LaunchedEffect
        val visibleInfo = scroll.layoutInfo.visibleItemsInfo.firstOrNull { it.key == targetId }
        val fullyVisible = visibleInfo != null &&
            visibleInfo.offset >= 0 &&
            visibleInfo.offset + visibleInfo.size <= scroll.layoutInfo.viewportEndOffset
        if (!fullyVisible) {
            withFrameNanos {}
            val lazyIndex = computeOutlineScrollIndex(rows, targetId, scroll.layoutInfo.totalItemsCount)
            if (lazyIndex != null) {
                scroll.scrollToItem(lazyIndex)
            }
        }
        repeat(6) {
            if (outline.pendingFocusId != targetId) return@LaunchedEffect
            val req = focusRequesters[targetId]
            if (req != null) {
                val ok = try {
                    req.requestFocus()
                    true
                } catch (_: Exception) {
                    false
                }
                if (ok) return@LaunchedEffect
            }
            withFrameNanos {}
        }
    }
    val hasSearchItem = node?.kind == "search"
    val hasEmptyNotice = !hasSearchItem && page.nodes.isEmpty() && page.next == null
    val beforeRecordTableItems = (if (node != null) 1 else 0) +
        (if (activeRecordSummary != null) 1 else 0) +
        (if (hasSearchItem || hasEmptyNotice) 1 else 0)
    LaunchedEffect(panelState.pendingScrollRequestId, recordTable, beforeRecordTableItems) {
        val targetId = panelState.pendingScrollRowId ?: return@LaunchedEffect
        val table = recordTable ?: return@LaunchedEffect
        if (table.target.appKey != BENCHMARK_APP_KEY) {
            panelState.consumePendingScroll()
            return@LaunchedEffect
        }
        val focusTarget = prepareBenchmarkFocusTarget(
            allRows = table.rows,
            columns = table.columns,
            query = panelState.query,
            sortKey = panelState.benchmarkSortKey,
            descending = panelState.benchmarkSortDescending,
            targetRowId = targetId,
            prefixItemCount = beforeRecordTableItems,
        )
        if (focusTarget == null) {
            panelState.consumePendingScroll()
            return@LaunchedEffect
        }
        if (focusTarget.clearQuery) {
            panelState.query = ""
        }
        try {
            // Wait for tab switch and list layout to settle before scrolling once.
            withFrameNanos { }
            if (scroll.layoutInfo.totalItemsCount <= focusTarget.listItemIndex) {
                withFrameNanos { }
            }
            scroll.scrollToItem(focusTarget.listItemIndex.coerceAtLeast(0), 0)
        } finally {
            panelState.consumePendingScroll()
        }
    }
    val canAdd = current && (node?.add ?: page.createRoot)
    val addMode = resolveDocsAddButtonMode(
        canAdd = canAdd,
        hasRecordTable = recordTable != null,
        hasRecordSummary = activeRecordSummary != null,
        recordTableResolved = recordTableResolved,
        recordSummaryResolved = recordSummaryResolved,
    )
    val showInlineAdd = addMode == DocsAddButtonMode.Inline
    val showFab = addMode == DocsAddButtonMode.Fab && !showOutlineBar
    var details by rememberSaveable { mutableStateOf(false) }
    Column(Modifier.fillMaxSize().imePadding()) {
    Box(Modifier.weight(1f).fillMaxWidth()) {
        LazyColumn(Modifier.fillMaxSize(), state = scroll, contentPadding = PaddingValues(bottom = if (showFab) 92.dp else 24.dp)) {
            if (node == null) {
                item {
                    Surface(onClick = { details = !details }, shape = MaterialTheme.shapes.small,
                        color = MaterialTheme.colorScheme.surface) {
                        Column(Modifier.fillMaxWidth().padding(horizontal = 10.dp, vertical = 10.dp)) {
                            Text(if (details) "表示・同期の確認 ▴" else "表示・同期の確認 ▾",
                                color = MaterialTheme.colorScheme.primary, style = MaterialTheme.typography.labelMedium)
                            if (details) {
                                val scope = if (project == null) "個人のDocs" else "選択中のプロジェクト"
                                val source = if (page.offline) "端末の保存内容" else "サーバーの取得結果"
                                Text("$scope ・ $source ・ ${page.nodes.size}件", style = MaterialTheme.typography.bodySmall)
                            }
                        }
                    }
                }
            } else {
                item {
                    if (page.ancestors.size > 1) {
                        Actions {
                            page.ancestors.dropLast(1).forEach { ancestor ->
                                TextButton({ openAncestor(ancestor.text("id")) }) {
                                    Text(if (ancestor.str("system_key") == "project_information_root") "プロジェクト" else ancestor.str("title"))
                                }
                            }
                        }
                    }
                    DocTarget(node) {
                        Column(Modifier.fillMaxWidth().padding(vertical = 8.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                            val title = node.label(page.ancestors.lastOrNull()?.str("system_key"))
                            if (current && node.edit) InlineTitle(edits, node, page.offline,
                                MaterialTheme.typography.titleLarge.copy(fontWeight = FontWeight.SemiBold))
                            else SelectionContainer {
                                Text(if (node.blank) "空行" else title, Modifier.fillMaxWidth(),
                                    style = MaterialTheme.typography.titleLarge, fontWeight = FontWeight.SemiBold)
                            }
                            if (node.typed) SelectionContainer { Source(node) }
                        }
                    }
                }
            }
            if (activeRecordSummary != null) {
                item(key = "bench-record-summary:${node?.id}") {
                    BenchmarkRecordSummaryCard(activeRecordSummary)
                }
            }
            if (hasSearchItem) {
                item { SavedSearch(client, node, project, show) }
            } else if (hasEmptyNotice) item {
                Notice(if (node == null) "表示できるページがありません。" else "下の階層に段落はありません。")
            }
            val activeTable = recordTable
            if (activeTable != null) {
                recordTableItems(
                    data = activeTable,
                    state = panelState,
                    runsByDoc = benchmarkRuns,
                    open = show,
                    onOpenReadAcross = { panelState.readAcrossRun = it },
                )
            } else if (eagerRecordTable && !recordTableResolved) {
                item(key = "record-table-loading:${node?.id}") {
                    RecordTableLoadingPlaceholder(recordLoadingProgress)
                }
            }
            if (node == null) {
                items(page.nodes, key = { it.id }) { child ->
                    DocTarget(child) {
                        if (child.blank) {
                            TextButton({ show(child.id) }, Modifier.fillMaxWidth().semantics { contentDescription = "空行を開く" }) { Spacer(Modifier.height(16.dp)) }
                        } else PageRow(child.label(), child.description, hasChildren = child.id in page.hasChildren) { show(child.id) }
                    }
                }
            } else {
                items(rows, key = { if (it.footer) "more:${it.node.id}" else it.node.id }) { row ->
                    val child = row.node
                    // 計測レコードでは画面に入ったターンだけ本文まで展開する。
                    if (measurement && !row.footer && child.id in row.owner.hasChildren &&
                        ((row.depth == 0 && child.title.matches(Regex("ターン[0-9]+"))) ||
                            (row.depth == 1 && child.title in setOf("ユーザー発言", "応答")))) {
                        LaunchedEffect(tree, child.id) {
                            if (tree[child.id] == null) tree.load(child.id)
                        }
                    }
                    val branch = tree[child.id]
                    val depth = row.depth + if (row.footer) 1 else 0
                    val isLocalDraft = outline.isLocalDraft(child.id)
                    val isOutlineEditable = current && !child.typed && (child.edit || isLocalDraft)
                    val requester = if (isOutlineEditable) remember(child.id) {
                        focusRequesters.getOrPut(child.id) { FocusRequester() }
                    } else null
                    Column(Modifier.fillMaxWidth().padding(start = (depth.coerceAtMost(8) * 16).dp)) {
                        if (row.footer) {
                            if (branch != null) BranchStatus(branch) { tree.load(child.id) }
                        } else {
                            DocTarget(child) {
                                DocRow(child.label(row.owner.parent?.key), child.block.startsWith("heading"),
                                    expanded = branch != null,
                                    toggle = if (child.id in row.owner.hasChildren) ({ tree.toggle(child.id) }) else null,
                                    open = { show(child.id) },
                                    inlineTitle = if (current && (child.edit || isLocalDraft)) {
                                        if (isOutlineEditable) {
                                            { style ->
                                                InlineTitle(
                                                    edits = edits,
                                                    node = child,
                                                    offline = row.owner.offline || !online,
                                                    style = style,
                                                    focusRequester = requester,
                                                    handoff = outline,
                                                    onFocusChange = { focused ->
                                                        if (focused) outline.onRowFocused(child.id)
                                                        else outline.onRowBlurred(child.id)
                                                    },
                                                    onEnter = if (row.owner.parent?.add == true) ({ d -> outline.onEnter(row, d) }) else null,
                                                    onIndent = if (child.move || isLocalDraft) ({ d -> outline.indent(row, d) }) else null,
                                                    onOutdent = if (child.move || isLocalDraft) ({ d -> outline.outdent(row, d) }) else null,
                                                    onBlurEmpty = { outline.discardIfEmpty(child.id) },
                                                    onDraftBound = { d -> outline.bindDraft(d) },
                                                    open = if (isLocalDraft || child.localQueued) null else ({ show(child.id) }),
                                                )
                                            }
                                        } else {
                                            { style -> InlineTitle(edits, child, row.owner.offline || !online, style) { show(child.id) } }
                                        }
                                    } else null)
                            }
                            if (row.owner.showsSource(child)) SelectionContainer {
                                if (measurement && row.owner.parent?.title == "応答") {
                                    Text(child.content ?: "本文を取得できません。", Modifier.fillMaxWidth().padding(vertical = 8.dp),
                                        style = MaterialTheme.typography.bodyLarge)
                                } else Source(child)
                            }
                        }
                    }
                }
            }
            item {
                ActionStatus(action)
                page.next?.let { cursor ->
                    OutlinedButton({ action.run {
                        val previous = controller.page
                        val next = previous.append(client.browse(node?.id, project, cursor))
                        if (controller.page === previous) {
                            controller.updatePage(next)
                        }
                    } }, enabled = current && !action.busy) { Text("次のページ") }
                }
                if (showInlineAdd) {
                    OutlinedButton(
                        onClick = { edit(Editor("create", parent = node, offline = page.offline)) },
                        modifier = Modifier.fillMaxWidth().padding(top = 8.dp).heightIn(min = 48.dp),
                    ) {
                        Text("段落を追加")
                    }
                }
            }
        }
        if (showFab) {
            val aoi = MaterialTheme.aoiColors
            FloatingActionButton(
                containerColor = aoi.actionContainer, contentColor = aoi.onActionContainer,
                onClick = { edit(Editor("create", parent = node, offline = page.offline)) },
                modifier = Modifier.align(Alignment.BottomEnd).padding(end = 4.dp, bottom = 16.dp).semantics {
                    contentDescription = if (node == null) "新しいページ" else "段落を追加"
                },
            ) { DocMark(DocIcon.Add) }
        }
        panelState.readAcrossRun?.let { runMeta ->
            BenchmarkReadAcrossDialog(
                client = client,
                runMeta = runMeta,
                runsByRunId = runsByRunId,
                onDismiss = { panelState.readAcrossRun = null },
            )
        }
    }
    if (!showOutlineBar && outline.notice != null) {
        Text(
            outline.notice.orEmpty(),
            color = MaterialTheme.colorScheme.error,
            style = MaterialTheme.typography.bodySmall,
            modifier = Modifier.fillMaxWidth().padding(horizontal = 8.dp, vertical = 4.dp),
        )
    }
    if (showOutlineBar) {
        val activeRow = requireNotNull(focusedRow)
        val pageNode = requireNotNull(node)
        val isDraft = outline.isLocalDraft(activeRow.node.id)
        val canOutdent = canOutdentRow(activeRow, rows, pageNode.id, isDraft)
        val canIndent = canIndentRow(activeRow, isDraft)
        Surface(
            color = MaterialTheme.aoiColors.toolbarSurface,
            tonalElevation = 2.dp,
            modifier = Modifier.fillMaxWidth(),
        ) {
            Column(Modifier.fillMaxWidth()) {
                HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
                Row(
                    Modifier.fillMaxWidth().padding(horizontal = 4.dp, vertical = 2.dp),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(4.dp),
                ) {
                    IconButton(
                        onClick = { outline.outdentActive() },
                        enabled = canOutdent,
                        modifier = Modifier.sizeIn(minWidth = 48.dp, minHeight = 48.dp).semantics {
                            contentDescription = "1段上げる"
                        },
                    ) { DocMark(DocIcon.Outdent) }
                    IconButton(
                        onClick = { outline.indentActive() },
                        enabled = canIndent,
                        modifier = Modifier.sizeIn(minWidth = 48.dp, minHeight = 48.dp).semantics {
                            contentDescription = "1段下げる"
                        },
                    ) { DocMark(DocIcon.Indent) }
                    outline.notice?.let { msg ->
                        Text(
                            msg,
                            color = MaterialTheme.colorScheme.error,
                            style = MaterialTheme.typography.bodySmall,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                            modifier = Modifier.weight(1f).padding(horizontal = 4.dp),
                        )
                    }
                }
            }
        }
    }
    }
}

@Composable
private fun Source(node: Node) {
    Text(node.content ?: "本文を取得できません。",
        Modifier.fillMaxWidth().padding(vertical = 8.dp),
        fontFamily = if (node.block == "code") FontFamily.Monospace else FontFamily.Default)
}

@Composable
private fun BranchStatus(branch: Expansion, load: () -> Unit) {
    val page = branch.page
    if (page?.offline == true) OfflineHint(true)
    when {
        branch.loading -> Text("読み込み中…", style = MaterialTheme.typography.bodySmall)
        branch.failed -> TextButton(load) { Text("読み込みに失敗しました。再試行") }
        page?.next != null -> TextButton(load) { Text("次のページ") }
        page?.nodes.isNullOrEmpty() -> Text("表示できる段落はありません。", style = MaterialTheme.typography.bodySmall)
    }
}
