package com.aoitalk.mobile

import androidx.activity.compose.BackHandler
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.background
import androidx.compose.ui.unit.sp
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.layout.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clipToBounds
import androidx.compose.ui.layout.layout
import androidx.compose.ui.geometry.CornerRadius
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.platform.LocalFocusManager
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.lifecycle.ViewModelStore
import androidx.lifecycle.ViewModelStoreOwner
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.lifecycle.viewmodel.compose.viewModel
import androidx.navigation3.runtime.NavEntry
import androidx.navigation3.ui.NavDisplay
import com.aoitalk.mobile.chat.ChatScreen
import com.aoitalk.mobile.chat.ChatSync
import com.aoitalk.mobile.chat.FrontPage
import com.aoitalk.mobile.chat.LocalFront3d
import com.aoitalk.mobile.chat.model3dPages
import com.aoitalk.mobile.work.*
import com.aoitalk.mobile.docs.ClipScreen
import com.aoitalk.mobile.docs.DocsScreen
import com.aoitalk.mobile.operations.AppsScreen
import com.aoitalk.mobile.operations.OperationsScreen
import com.aoitalk.mobile.operations.PreferencesScreen
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.launch

internal val primaryTabs = linkedMapOf(
    "today" to "今日", "chat" to "チャット", "tasks" to "タスク",
    "docs" to "Docs", "filer" to "ファイル", "apps" to "Apps",
)

private val entries = linkedMapOf(
    "projects" to "プロジェクト", "board" to "カンバン", "work" to "チャット", "calendar" to "予定", "reports" to "レポート",
    "operations" to "運用", "automations" to "自動化", "finance" to "家計簿", "memory" to "記憶", "sync" to "同期",
)
private val names = primaryTabs + entries + mapOf("memo" to "一時メモ", "settings" to "設定", "preferences" to "詳細設定", "appearance" to "チャットの表示", "device" to "接続・ツール", "dots" to "AoiDots")

private val workRoutes = setOf("work", "board", "dots", "automations")

internal fun requiresWork(route: String) =
    route.substringBefore('/') in workRoutes || route == "preferences/models/agents" || route.startsWith("operations/crowdworks/")

@Composable
internal fun WorkspaceSwitch(route: String, work: Boolean, open: (String) -> Unit, guest: Boolean = false) {
    val choices = when (workspaceTab(route)) {
        "tasks" -> listOf("tasks" to "タスク", "calendar" to "予定") +
            if (guest) emptyList() else listOf("projects" to "プロジェクト", "reports" to "レポート")
        "docs" -> if (guest) return else listOf("docs" to "Docs", "memory" to "記憶")
        "apps" -> if (!work) return else listOf("apps" to "Apps") +
            listOf("finance" to "家計簿", "operations" to "運用", "automations" to "自動化")
        else -> return
    }
    val scroll = rememberScrollState()
    Row(Modifier.fillMaxWidth().horizontalScroll(scroll).padding(horizontal = 8.dp),
        horizontalArrangement = Arrangement.spacedBy(6.dp)) {
        choices.forEach { (target, label) ->
            FilterChip(selected = target == route, onClick = { open(target) }, label = { Text(label) })
        }
    }
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
internal fun AppShell(client: AuthenticatedClient, sync: SyncEngine, model: AppModel) {
    val owner = remember(client) { object : ViewModelStoreOwner { override val viewModelStore = ViewModelStore() } }
    DisposableEffect(owner) { onDispose { owner.viewModelStore.clear() } }
    val memory = viewModel<WorkspaceModel>(viewModelStoreOwner = owner) { WorkspaceModel(client) }
    val online by client.online.collectAsStateWithLifecycle()
    val pending by client.dotsPending.collectAsStateWithLifecycle()
    val drawer = rememberDrawerState(DrawerValue.Closed)
    val focus = LocalFocusManager.current
    val scope = rememberCoroutineScope()
    val screens = remember(client) { model.screenState }
    val stack = screens.stack
    val route = stack.last().substringBefore('/')
    var drawerSearch by remember(client) { mutableIntStateOf(0) }
    val pages = remember(client) { InPlaceHost() }
    var memoOpen by remember(client) { mutableStateOf(false) }
    // The shared-content form covers the whole shell, so navigating underneath cannot hide or drop it.
    val sharePages = remember(client) { InPlaceHost() }
    var sharing by remember(client) { mutableStateOf(false) }
    val share by model.shared.collectAsStateWithLifecycle()
    LaunchedEffect(client, share) {
        if (share != null) {
            focus.clearFocus()
            sharing = true
        }
    }
    LaunchedEffect(screens) {
        snapshotFlow { screens.stack.toList() to screens.lastChat }
            .collect { (routes, chat) -> model.saveScreens(routes, chat) }
    }
    val header = remember(client, stack.last()) { HeaderState() }
    var leaving by remember(client) { mutableStateOf<(() -> Unit)?>(null) }
    fun back() {
        header.onBack?.let { it(); return }
        if (header.dirty) {
            leaving = { if (stack.size > 1) stack.removeAt(stack.lastIndex) }
            return
        }
        focus.clearFocus()
        if (stack.size > 1) stack.removeAt(stack.lastIndex)
    }
    fun go(target: String) {
        if (!drawer.isClosed || drawer.isAnimationRunning) scope.launch { drawer.close() }
        focus.clearFocus()
        if (stack.last() == target) return
        if (target in primaryTabs || target == "work" || target == "board") {
            while (stack.size > 1) stack.removeAt(stack.lastIndex)
            stack[0] = target
        } else if (target in stack) {
            while (stack.last() != target) stack.removeAt(stack.lastIndex)
        } else stack.add(target)
    }
    val access by client.permissionRevision.collectAsStateWithLifecycle()
    val connection = remember(client) { WorkConnection(client) }
    // NavDisplay retains an entry while access is still loading. Its content must read the current store.
    val allowed by rememberUpdatedState(workAccess(connection, access))
    val work by rememberUpdatedState(rememberWorkStore(connection, allowed == true, access))
    val asks = work?.questionCount?.collectAsStateWithLifecycle(0)?.value ?: 0
    fun open(raw: String) {
        val target = workspaceRoute(raw)
        if (allowed == false && requiresWork(target)) return
        if (header.dirty && target != stack.last()) leaving = { go(target) } else go(target)
    }
    fun openTab(tab: String) = open(if (tab == "chat" && work != null) "work" else tab)
    leaving?.let { proceed ->
        Confirm("保存していない変更を破棄して移動しますか？", "移動", { leaving = null }) {
            leaving = null
            header.onDiscard?.invoke()
            proceed()
        }
    }
    val notificationToken by model.reminderTap.collectAsStateWithLifecycle()
    val identity by model.connection.collectAsStateWithLifecycle()
    com.aoitalk.mobile.notifications.ReminderBinding(client, notificationToken,
        verified = identity.client === client && !identity.checkAccount,
        consume = { model.reminderTap.compareAndSet(notificationToken, null) },
        open = { route ->
            if (route.startsWith("chat/")) {
                val roomId = route.removePrefix("chat/")
                screens.following.read(roomId to null)?.value = true
                screens.following.clear()
            }
            open(route)
        })
    val pendingRoute by model.link.collectAsStateWithLifecycle()
    LaunchedEffect(allowed) {
        if (allowed == false) {
            stack.removeAll(::requiresWork)
            if (stack.isEmpty()) stack.add("today")
        }
    }
    LaunchedEffect(client, pendingRoute, allowed) {
        if (allowed == null && pendingRoute?.let(::requiresWork) == true) return@LaunchedEffect
        pendingRoute?.let { destination -> open(destination); model.consumeLink() }
    }
    val project by client.projectId.collectAsStateWithLifecycle()
    LaunchedEffect(client, online, project) {
        if (online) {
            client.files.resume()
            memory.resumePending()
        }
    }
    LaunchedEffect(client, online, project, access) {
        if (online) sync.resumePull(opened = false)
    }
    // A save that Android froze in the background goes out as soon as the app is in front again.
    androidx.lifecycle.compose.LifecycleEventEffect(androidx.lifecycle.Lifecycle.Event.ON_START) {
        if (online) client.files.launch { client.files.resume() }
        sync.resumePull(opened = true)
    }
    LaunchedEffect(client, online) {
        if (online && sync.state.value.pending.any { it.state in setOf("queued", "retry") }) {
            try {
                sync.sync(pull = false)
            } catch (error: CancellationException) {
                throw error
            } catch (_: Exception) {
                // The durable queue owns both the error and the original edit.
            }
        }
    }
    com.aoitalk.mobile.docs.AutoMediaDownloads(client)
    // Loading a 3D page takes seconds, so both models keep running while other screens are used.
    val front3d = remember(client) { model3dPages.associateWith { FrontPage(kept = true) } }
    DisposableEffect(front3d) { onDispose { front3d.values.forEach { it.release() } } }
    // The drawer is outside the screen area; it needs the screen state too.
    CompositionLocalProvider(LocalInPlace provides pages, LocalFilesState provides screens, LocalFront3d provides front3d) {
    WorkClock {
    ChatSync(connection, work != null) {
        com.aoitalk.mobile.notifications.ChatBinding(client, work, identity.client === client && !identity.checkAccount,
            com.aoitalk.mobile.chat.localChat.current.chat)
        ModalNavigationDrawer(
            drawerState = drawer,
            gesturesEnabled = drawer.isOpen || !stack.last().startsWith("work/"),
            drawerContent = {
                ModalDrawerSheet(Modifier.widthIn(max = 322.dp)) {
                    WorkspaceDrawer(client, drawer.isOpen, ::open, searchRequest = drawerSearch)
                }
            },
        ) {
            Column(Modifier.fillMaxSize()) {
                val scoped = hasWorkspaceScope(stack.last()) && !header.immersive
                if (scoped) WorkspaceScopeBar(client, taskCounts = header.taskCounts) { change ->
                    if (header.dirty) leaving = change else change()
                }
                val syncStatus by sync.state.collectAsStateWithLifecycle()
                if (!header.hidden && !stack.last().startsWith("work/")) Row(Modifier.fillMaxWidth().background(MaterialTheme.colorScheme.surface)
                    .heightIn(min = if (scoped) 48.dp else 64.dp).padding(horizontal = 8.dp), verticalAlignment = Alignment.CenterVertically) {
                    if (stack.size > 1 || header.hasBack) {
                        IconButton(::back, Modifier.size(44.dp).semantics { contentDescription = "戻る" }) { Mark("back") }
                    } else {
                        IconButton({ scope.launch { drawer.open() } },
                            Modifier.size(44.dp).semantics { contentDescription = "メニュー" }) { Mark("menu") }
                    }
                    Column(Modifier.weight(1f).padding(start = 6.dp)) {
                        Text(header.overrideTitle ?: names[route] ?: "AoiTalk",
                            maxLines = 1, overflow = TextOverflow.Ellipsis, fontWeight = FontWeight.Bold,
                            fontSize = if (route == "calendar") 16.sp else 21.sp)
                        header.subtitle?.let {
                            Text(it, fontSize = 12.sp, lineHeight = 16.sp, maxLines = 1,
                                color = MaterialTheme.colorScheme.onSurfaceVariant)
                        }
                    }
                    IconButton({ open("sync") }, Modifier.size(44.dp).semantics {
                        contentDescription = if (!online) "オフライン" else "同期状況"
                    }) {
                        if (syncStatus.running) CircularProgressIndicator(Modifier.size(17.dp), strokeWidth = 2.dp)
                        else Mark(if (online) "cloud" else "offline")
                    }
                    HeaderMenu(header)
                    if (work != null && stack.last() in listOf("work", "board")) {
                        val board = route == "board"
                        IconButton({ open(if (board) "work" else "board") }, Modifier.semantics {
                            contentDescription = if (board) "一覧に切り替え" else "カンバンに切り替え"
                        }) { Mark(if (board) "list" else "board") }
                    } else if (work != null && route != "dots") IconButton({ open("dots") }, Modifier.size(44.dp).semantics {
                        contentDescription = if (pending) "AoiDots・対応待ち" else "AoiDots"
                    }) { Mark("dots") }
                    if (route != "settings") IconButton({ open("settings") },
                        Modifier.size(44.dp).semantics { contentDescription = "設定" }) { Mark("settings") }
                }
                CompositionLocalProvider(LocalWorkHost provides WorkHost(client, com.aoitalk.mobile.chat.localChat.current, work), CurrentHeader provides header, LocalFilesState provides screens, LocalWorkLinks provides remember(work, header) { WorkLinks(work, ::open) }) {
                    // Separate tab roots must never share an outgoing NavDisplay scene.
                    // Detail pushes and predictive back keep the same host within a tab.
                    Box(Modifier.weight(1f).fillMaxWidth()) {
                    key(stack.first()) {
                        NavDisplay(
                            backStack = stack, onBack = ::back,
                            modifier = Modifier.fillMaxSize(),
                            entryProvider = { key -> NavEntry(key) {
                                Column(Modifier.fillMaxSize().padding(horizontal = if (key.substringBefore('/') in primaryTabs || workspaceTab(key) == "chat") 0.dp else 10.dp)) {
                                    val page = key.substringBefore('/')
                                    if (key == page && page != "dots") WorkspaceSections(page, client, ::open)
                                    if (requiresWork(key) && work == null) {
                                        if (allowed == null) LinearProgressIndicator(Modifier.fillMaxWidth())
                                    } else when (key.substringBefore('/')) {
                                        "today" -> TodayScreen(work, client, ::open)
                                        "work" -> if (key == "work") WorkList(requireNotNull(work), ::open)
                                            else WorkScreen(requireNotNull(work), key.substringAfter('/').substringBefore('/'),
                                                key.split('/').getOrNull(2), ::open, back = { if (stack.size > 1) back() else openTab("chat") })
                                        "board" -> WorkBoard(requireNotNull(work), ::open)
                                        "chat", "dots" -> ChatScreen(client, page == "dots",
                                            key.substringAfter('/', "").ifBlank { null },
                                            onOpenDrawer = { search ->
                                                if (search) drawerSearch++
                                                scope.launch { drawer.open() }
                                            },
                                            onNavigate = ::open)
                                        "tasks", "calendar" -> TaskScreen(client, sync, key.substringBefore('/') == "calendar",
                                            key.substringAfter('/', "").ifBlank { null }, onChat = { open("work/$it") }) { open("sync") }
                                        "filer" -> FilesScreen(client, key)
                                        // "docs/<id>/personal" opens an owner-library page even while a project is selected.
                                        "docs" -> key.substringAfter('/', "").let { rest ->
                                            DocsScreen(client, rest.substringBefore('/').ifBlank { null },
                                                personal = rest.substringAfter('/', "") == "personal")
                                        }
                                        "projects" -> Projects(client, ::open, key.substringAfter('/', "").ifBlank { null })
                                        "sync" -> SyncPanel(client, sync)
                                        "settings" -> Settings(client, model, ::open, memory::personalFactChanged) { memoOpen = true }
                                        "preferences" -> when (key) {
                                            "preferences/models/agents" -> com.aoitalk.mobile.operations.Agents(client, ::open, ::back)
                                            "preferences/calendar" -> com.aoitalk.mobile.notifications.CalendarAccount(client, ::back)
                                            "preferences/notifications" -> com.aoitalk.mobile.operations.NotificationPreferences(client, ::back)
                                            else -> PreferencesScreen(client, ::open, models = key == "preferences/models")
                                        }
                                        "appearance" -> com.aoitalk.mobile.chat.ChatAppearanceScreen(client, ::back)
                                        "memory" -> {
                                            val state by memory.screen.collectAsStateWithLifecycle()
                                            Workspace(state, memory)
                                        }
                                        "apps" -> if (key == "apps/characters") {
                                            com.aoitalk.mobile.operations.SharedCharacters(client, ::back)
                                        } else AppsScreen(client, ::open, key.substringAfter('/', "").ifBlank { null })
                                        "reports", "finance" -> ReportsScreen(client, initialFinance = key == "finance", openTask = { open("tasks/$it") },
                                            openDocs = { open("docs/$it/personal") })
                                        "operations", "automations" -> if (key.startsWith("operations/crowdworks/")) {
                                            com.aoitalk.mobile.operations.Fulfillment(client, key.substringAfterLast('/'),
                                                archived = false, open = ::open, close = ::back)
                                        } else OperationsScreen(client, ::open, initialAutomations = key == "automations")
                                        "device" -> com.aoitalk.mobile.settings.NativeSettings(client, ::open)
                                    }
                                }
                            } },
                        )
                    }
                    InPlaceLayer(pages)
                    }
                }
                if (workspaceTab(route) == "chat") {
                    ChatTabBar { PrimaryBar(route, ::openTab, showTopDivider = false, asks = asks) }
                } else if ((workspaceTab(route) in primaryTabs || route == "settings") && !WindowInsets.isImeVisible) {
                    PrimaryBar(route, ::openTab, asks = asks)
                }
            }
            WorkspaceMemo(client, memoOpen) { memoOpen = false }
            BackHandler(stack.size == 1 && route == "board") { open("work") }
            BackHandler(drawer.isOpen) { scope.launch { drawer.close() } }
        }
    }
    }
    if (sharing) CompositionLocalProvider(LocalInPlace provides sharePages) {
        // ClipScreen consumes the incoming share. Wait for the destination list on cold start,
        // then keep an open clip form intact across permission checks and additional shares.
        var clipping by remember { mutableStateOf(false) }
        if (!clipping && allowed == null) {
            AlertDialog(onDismissRequest = { clipping = true },
                title = { Text("共有先を確認しています") },
                text = { LinearProgressIndicator(Modifier.fillMaxWidth()) },
                confirmButton = { TextButton({ clipping = true }) { Text("クリップで開く") } })
        } else if (clipping || !workShare(work, client, share, model::consumeShare, { sharing = false }, ::open)) {
            SideEffect { clipping = true }
            ClipScreen(client, null, { sharing = false }, share, model::consumeShare) { id ->
                sharing = false
                open("docs/$id/personal")
            }
        }
    }
    InPlaceLayer(sharePages)
    }
}

// MainActivity already applies the larger of the system and IME insets.
// Let the keyboard cover the tabs before moving the composer above it.
internal fun visibleTabHeight(height: Int, ime: Int, systemBars: Int): Int =
    (height - (ime - systemBars).coerceAtLeast(0)).coerceAtLeast(0)

@Composable
private fun ChatTabBar(content: @Composable () -> Unit) {
    val ime = WindowInsets.ime
    val bars = WindowInsets.systemBars
    Box(Modifier.clipToBounds().layout { measurable, constraints ->
        val bar = measurable.measure(constraints)
        val visible = visibleTabHeight(bar.height, ime.getBottom(this), bars.getBottom(this))
        layout(bar.width, visible) {
            if (visible > 0) bar.placeRelative(0, 0)
        }
    }) { content() }
}

@Composable
internal fun Mark(name: String) {
    val color = LocalContentColor.current
    Canvas(Modifier.size(23.dp)) {
        val u = size.width / 24f
        val stroke = Stroke(1.85f * u, cap = StrokeCap.Round)
        fun point(x: Int, y: Int) = Offset(x * u, y * u)
        fun line(x: Int, y: Int, a: Int, b: Int) = drawLine(color, point(x, y), point(a, b), stroke.width, StrokeCap.Round)
        fun frame(x: Int, y: Int, width: Int, height: Int) = drawRoundRect(color, point(x, y),
            Size(width * u, height * u), CornerRadius(2 * u), style = stroke)
        when (name) {
            "today" -> {
                drawCircle(color, 4*u, point(12,12), style = stroke)
                line(12,2,12,4); line(12,20,12,22); line(2,12,4,12); line(20,12,22,12)
                line(5,5,6,6); line(18,18,19,19); line(5,19,6,18); line(18,6,19,5)
            }
            "board" -> { frame(2,4,5,16); frame(10,4,5,10); frame(18,4,4,13) }
            "list" -> for (y in listOf(5, 12, 19)) { line(3,y,4,y); line(9,y,21,y) }
            "apps" -> { for (x in listOf(3, 14)) for (y in listOf(3,14)) frame(x,y,7,7) }
            "reports" -> { line(2,18,8,10); line(8,10,13,14); line(13,14,21,5); line(16,5,21,5); line(21,5,21,10) }
            "operations" -> { frame(2,4,20,16); line(10,9,7,12); line(7,12,10,15); line(14,9,17,12); line(17,12,14,15) }
            "finance" -> { frame(3,4,17,16); frame(13,9,9,6) }
            "search" -> { drawCircle(color, 7*u, point(10,10), style = stroke); line(15,15,21,21) }
            "close" -> { line(6,6,18,18); line(6,18,18,6) }
            "more" -> for (x in listOf(5, 12, 19)) drawCircle(color, 1.75f * u, point(x,12))
            "dots" -> {
                frame(3, 8, 18, 12); line(12, 8, 12, 4); line(1, 13, 3, 13); line(21, 13, 23, 13)
                drawCircle(color, 1.4f*u, point(8,14)); drawCircle(color, 1.4f*u, point(16,14))
                drawCircle(color, 2*u, point(12,3), style = stroke)
            }
            "cloud", "offline" -> {
                drawPath(Path().apply {
                    moveTo(15*u,18*u); lineTo(6*u,18*u)
                    cubicTo(0f,18*u,0f,10*u,6*u,10*u)
                    cubicTo(7*u,2*u,18*u,3*u,18*u,10*u)
                    cubicTo(21*u,10*u,22*u,12*u,22*u,14*u)
                }, color, style=stroke)
                if (name == "cloud") { line(15,17,17,19); line(17,19,22,14) } else line(4,3,20,21)
            }
            "menu" -> for (y in listOf(5, 12, 19)) line(3, y, 21, y)
            "plus" -> { line(12, 5, 12, 19); line(5, 12, 19, 12) }
            "group" -> {
                drawCircle(color, 3.2f * u, point(9, 8), style = stroke); drawCircle(color, 2.6f * u, point(17, 9), style = stroke)
                drawArc(color, 180f, 180f, false, point(2, 14), Size(14 * u, 12 * u), style = stroke)
                drawArc(color, 200f, 140f, false, point(12, 14), Size(10 * u, 10 * u), style = stroke)
            }
            "mic" -> {
                frame(9, 2, 6, 12)
                drawArc(color, 0f, 180f, false, point(5, 4), Size(14*u, 14*u), style = stroke)
                line(12, 18, 12, 22); line(9, 22, 15, 22)
            }
            "diff" -> { line(3, 8, 11, 8); line(7, 4, 7, 12); line(13, 16, 21, 16) }
            "screen" -> { frame(2, 3, 20, 14); line(12, 17, 12, 21); line(7, 21, 17, 21) }
            "image" -> {
                frame(3, 3, 18, 18)
                drawCircle(color, 2*u, point(9, 9), style = stroke)
                line(4, 18, 9, 14); line(9, 14, 12, 16); line(12, 16, 17, 11); line(17, 11, 21, 15)
            }
            "filter" -> { line(4, 6, 20, 6); line(7, 12, 17, 12); line(10, 18, 14, 18) }
            "projects" -> { frame(3, 7, 18, 13); line(9, 7, 9, 4); line(9, 4, 15, 4); line(15, 4, 15, 7) }
            "automations" -> { line(13, 2, 6, 13); line(6, 13, 12, 13); line(12, 13, 10, 22); line(10, 22, 18, 10); line(18, 10, 12, 10); line(12, 10, 13, 2) }
            "memo" -> { line(4, 20, 8, 19); line(8, 19, 19, 8); line(19, 8, 16, 5); line(16, 5, 5, 16); line(5, 16, 4, 20) }
            "memory" -> { line(6, 3, 18, 3); line(18, 3, 18, 21); line(18, 21, 12, 16); line(12, 16, 6, 21); line(6, 21, 6, 3) }
            "back" -> { line(3, 12, 21, 12); line(3, 12, 10, 5); line(3, 12, 10, 19) }
            "settings" -> {
                drawCircle(color, 3.5f * u, style = stroke)
                drawCircle(color, 8f * u, style = stroke)
                for (i in 0..7) {
                    val a = Math.PI * i / 4
                    val offset = Offset(kotlin.math.cos(a).toFloat(), kotlin.math.sin(a).toFloat()) * u
                    drawLine(color, center + offset * 8f, center + offset * 10f, stroke.width, StrokeCap.Round)
                }
            }
            "chat" -> {
                drawPath(Path().apply {
                    moveTo(3*u, 4*u); lineTo(21*u, 4*u); lineTo(21*u, 17*u); lineTo(10*u, 17*u)
                    lineTo(4*u, 21*u); lineTo(4*u, 17*u); lineTo(3*u, 17*u); close()
                }, color, style = stroke)
                line(8, 9, 16, 9); line(8, 13, 12, 13)
            }
            "tasks" -> { frame(3, 3, 18, 18); line(7, 12, 11, 16); line(11, 16, 17, 8) }
            "calendar" -> { frame(3, 5, 18, 16); line(3, 10, 21, 10); line(8, 3, 8, 7); line(16, 3, 16, 7); line(8, 15, 10, 15) }
            "filer" -> { frame(2, 7, 20, 13); line(3, 7, 3, 4); line(3, 4, 10, 4); line(10, 4, 13, 7) }
            "docs" -> { frame(5, 2, 14, 20); line(9, 8, 15, 8); line(9, 12, 15, 12); line(9, 16, 13, 16) }
        }
    }
}
