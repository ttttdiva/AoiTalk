package com.aoitalk.mobile

import androidx.activity.compose.BackHandler
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalFocusManager
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp

import androidx.compose.foundation.background
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.sp
import kotlinx.coroutines.launch

@Composable
internal fun BoxScope.GuestCreate(label: String, create: () -> Unit) {
    val aoi = MaterialTheme.aoiColors
    FloatingActionButton(onClick = create,
        modifier = Modifier.align(Alignment.BottomEnd).padding(16.dp).semantics { contentDescription = label },
        containerColor = aoi.actionContainer, contentColor = aoi.onActionContainer,
    ) { Text("＋", fontSize = 24.sp) }
}

@Composable
internal fun GuestEmpty(text: String) {
    Box(Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 64.dp), contentAlignment = Alignment.Center) {
        Text(text, color = MaterialTheme.colorScheme.onSurfaceVariant)
    }
}

/** The local workspace never constructs an authenticated client, sync engine or delivery queue. */
@OptIn(ExperimentalLayoutApi::class)
@Composable
internal fun LocalWorkspace(state: Connection, model: AppModel) {
    var tab by rememberSaveable { mutableStateOf("today") }
    var settings by rememberSaveable { mutableStateOf(false) }
    val focus = LocalFocusManager.current
    val connect = if (state.requiresSignIn) "再ログイン" else "ログイン"
    val drawer = rememberDrawerState(DrawerValue.Closed)
    val scope = rememberCoroutineScope()
    val header = remember(tab, settings) { HeaderState() }
    var pending by remember { mutableStateOf(false) }
    fun leave(action: () -> Unit) {
        focus.clearFocus()
        if (header.dirty) pending = true else action()
    }
    fun navigate(target: String) {
        scope.launch { drawer.close() }
        leave {
            settings = target == "settings"
            if (!settings) tab = target
        }
    }
    BackHandler(settings || tab != "today") {
        header.onBack?.invoke() ?: run { if (settings) settings = false else navigate("today") }
    }
    ModalNavigationDrawer(drawerState = drawer, drawerContent = {
        ModalDrawerSheet {
            Column(Modifier.verticalScroll(rememberScrollState()).padding(horizontal = 12.dp)) {
                Heading("AoiTalk", Modifier.padding(start = 12.dp, top = 20.dp))
                Text("端末内 · 匿名モード", Modifier.padding(12.dp), color = MaterialTheme.colorScheme.onSurfaceVariant)
                for ((key, label) in (primaryTabs - "apps") + ("settings" to "設定")) {
                    NavigationDrawerItem(label = { Text(label) }, icon = { Mark(key) },
                        selected = if (settings) key == "settings" else key == workspaceTab(tab), onClick = { navigate(key) })
                }
                HorizontalDivider(Modifier.padding(vertical = 8.dp))
                if (BuildConfig.DEBUG) {
                    val context = androidx.compose.ui.platform.LocalContext.current
                    NavigationDrawerItem(label = { Text("仕事のチャットを試す") }, selected = false, onClick = {
                        context.startActivity(android.content.Intent().setClassName(context, "com.aoitalk.mobile.work.WorkDemo"))
                    })
                }
                NavigationDrawerItem(label = { Text(connect) }, icon = { Mark("offline") },
                    selected = false, onClick = { scope.launch { drawer.close() }; leave(model::openLogin) })
            }
        }
    }) {
        Column(Modifier.fillMaxSize()) {
            Row(Modifier.fillMaxWidth().background(MaterialTheme.colorScheme.surface)
                .heightIn(min = 64.dp).padding(horizontal = 8.dp), verticalAlignment = Alignment.CenterVertically) {
                if (settings || header.overrideTitle != null) {
                    IconButton({ header.onBack?.invoke() ?: run { settings = false } },
                        Modifier.size(44.dp).semantics { contentDescription = "戻る" }) { Mark("back") }
                } else {
                    IconButton({ focus.clearFocus(); scope.launch { drawer.open() } },
                        Modifier.size(44.dp).semantics { contentDescription = "メニュー" }) { Mark("menu") }
                }
                Text(header.overrideTitle ?: if (settings) "設定" else if (tab == "calendar") "予定" else primaryTabs.getValue(tab),
                    Modifier.weight(1f).padding(start = 6.dp), maxLines = 1, overflow = TextOverflow.Ellipsis,
                    fontSize = if (tab == "calendar") 16.sp else 21.sp, fontWeight = FontWeight.Bold)
                if (!settings) {
                    IconButton({ leave(model::openLogin) },
                        Modifier.size(44.dp).semantics { contentDescription = connect }, enabled = !state.busy) { Mark("offline") }
                    HeaderMenu(header)
                    IconButton({ navigate("settings") }, Modifier.size(44.dp).semantics { contentDescription = "設定" }) { Mark("settings") }
                }
            }
            if (state.requiresSignIn && !settings) {
                Row(Modifier.fillMaxWidth().padding(horizontal = 12.dp), verticalAlignment = Alignment.CenterVertically) {
                    if (state.canRetryRestore) {
                        Text("接続を確認できません。端末内のみ表示中です。", Modifier.weight(1f), fontSize = 13.sp)
                        TextButton({ leave(model::retryRestore) }, enabled = !state.busy) { Text("再接続") }
                        TextButton({ leave(model::openLogin) }, enabled = !state.busy) { Text("再ログイン") }
                    } else {
                        Text("端末内のみ表示中。同期には再ログインが必要です。", Modifier.weight(1f), fontSize = 13.sp)
                        TextButton({ leave(model::openLogin) }, enabled = !state.busy) { Text("再ログイン") }
                    }
                }
            }
            if (!settings) WorkspaceSwitch(tab, false, ::navigate, guest = true)
            Box(Modifier.weight(1f).fillMaxWidth()) {
                CompositionLocalProvider(CurrentHeader provides header) {
                    when {
                        settings -> GuestSettings(state, model)
                        tab == "today" -> com.aoitalk.mobile.work.GuestToday(model.store, ::navigate)
                        tab == "chat" -> GuestChat(model.store) { leave(model::openLogin) }
                        tab == "tasks" || tab == "calendar" -> GuestTasks(model.store, tab == "calendar")
                        else -> GuestLibrary(model.store, tab == "docs") { leave(model::openLogin) }
                    }
                }
            }
            if (!WindowInsets.isImeVisible) PrimaryBar(if (settings) "settings" else tab, ::navigate, guest = true)
        }
        BackHandler(drawer.isOpen) { scope.launch { drawer.close() } }
    }
    if (pending) AlertDialog(onDismissRequest = { pending = false }, title = { Text("保存前の変更があります") },
        confirmButton = { TextButton({ pending = false }) { Text("編集に戻る") } })
}
