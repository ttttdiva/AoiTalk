package com.aoitalk.mobile.work

import android.content.Intent
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.BackHandler
import androidx.activity.compose.setContent
import androidx.activity.viewModels
import androidx.compose.foundation.isSystemInDarkTheme
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.lifecycle.ViewModel
import androidx.lifecycle.ViewModelProvider
import androidx.lifecycle.viewModelScope
import androidx.navigation3.runtime.NavEntry
import androidx.navigation3.ui.NavDisplay
import com.aoitalk.mobile.*
import com.aoitalk.mobile.docs.DocsScreen
import com.aoitalk.mobile.docs.Picture
import com.aoitalk.mobile.notifications.rememberDemoQuestions
import com.aoitalk.mobile.operations.AppsScreen
import kotlinx.coroutines.launch

/** No account, network or production storage. The shell survives rotation with its own in-memory outbox. */
class WorkDemo : ComponentActivity() {
    private val model by viewModels<DemoModel> {
        object : ViewModelProvider.Factory {
            @Suppress("UNCHECKED_CAST")
            override fun <T : ViewModel> create(modelClass: Class<T>): T =
                DemoModel(intent.getBooleanExtra("benchmark", false), intent.getStringExtra("route") ?: "today") as T
        }
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        if (intent.action == "demo.questions") {
            model.stack.clear()
            model.stack.add("today")
        }
        if (intent.hasExtra("online")) model.demo.online.value = intent.getBooleanExtra("online", true)
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContent {
            AoiTalkTheme(isSystemInDarkTheme()) {
                WorkClock { DemoShell(model, ::finish) }
            }
        }
    }
}

private class DemoModel(val benchmark: Boolean, route: String) : ViewModel() {
    val demo = DemoServer(benchmark)
    val store = WorkStore(demo.client, viewModelScope)
    val questions = com.aoitalk.mobile.notifications.DemoQuestions(store)
    val stack = mutableStateListOf(workspaceRoute(route))
    init { viewModelScope.launch { store.run() } }
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun DemoShell(model: DemoModel, finish: () -> Unit) {
    val demo = model.demo
    val client = demo.client
    val store = model.store
    val stack = model.stack
    val key = stack.last()
    val section = key.substringBefore('/')
    val room = key.startsWith("work/")
    val header = remember(key) { HeaderState() }
    val online by demo.online.collectAsState()
    val state by store.state.collectAsState()
    val replies = if (!model.benchmark) rememberDemoQuestions(model.questions) else null
    fun open(raw: String) {
        val target = if (raw == "chat") "work" else workspaceRoute(raw)
        if (target == stack.last()) return
        if (raw in primaryTabs || target == "board" || target == "work") {
            while (stack.size > 1) stack.removeAt(stack.lastIndex)
            stack[0] = target
        } else if (target in stack) {
            while (stack.last() != target) stack.removeAt(stack.lastIndex)
        } else stack.add(target)
    }
    fun back() {
        header.onBack?.let { it(); return }
        if (stack.size == 1) finish() else stack.removeAt(stack.lastIndex)
    }
    BackHandler { back() }
    CompositionLocalProvider(
        LocalWorkHost provides remember(store) { WorkHost(client, null, store, voiceSample = "この写真を使って、販売ページを作ってください。") },
        LocalWorkLinks provides remember(store) { WorkLinks(store, ::open) },
        CurrentHeader provides header,
        LocalFilesState provides remember { WorkspaceScreenState() },
        LocalInPlace provides remember { InPlaceHost() },
    ) {
        Surface(Modifier.fillMaxSize()) {
            Column(Modifier.safeDrawingPadding()) {
                if (!room && !header.hidden) {
                    Row(Modifier.fillMaxWidth().padding(horizontal = 8.dp).heightIn(min = 56.dp),
                        verticalAlignment = Alignment.CenterVertically) {
                        IconButton(::back, Modifier.semantics { contentDescription = "戻る" }) { Mark("back") }
                        Text(header.overrideTitle ?: primaryTabs[workspaceTab(section)] ?: "設定", Modifier.weight(1f),
                            style = MaterialTheme.typography.titleLarge, maxLines = 1, overflow = TextOverflow.Ellipsis)
                        IconButton({ demo.online.value = !online }, Modifier.semantics {
                            contentDescription = if (online) "オフラインにする" else "接続する"
                        }) { Mark(if (online) "cloud" else "offline") }
                        HeaderMenu(header)
                        if (section != "settings") IconButton({ open("settings") },
                            Modifier.semantics { contentDescription = "設定" }) { Mark("settings") }
                    }
                }
                Box(Modifier.weight(1f)) {
                    key(stack.first()) {
                        NavDisplay(backStack = stack, onBack = ::back, entryProvider = { route -> NavEntry(route) {
                            Column(Modifier.fillMaxSize()) {
                                val page = route.substringBefore('/')
                                val id = route.split('/').getOrNull(1)
                                if (route in setOf("work", "board")) SectionTabs(route,
                                    linkedMapOf("work" to "仕事", "board" to "カンバン"), ::open)
                                when (page) {
                                    "today" -> TodayScreen(store, client, ::open, replies)
                                    "work" -> if (id == null) WorkList(store, ::open)
                                        else WorkScreen(store, id, route.split('/').getOrNull(2), ::open, back = ::back)
                                    "board" -> WorkBoard(store, ::open)
                                    "tasks" -> LazyColumn(Modifier.padding(horizontal = 16.dp)) {
                                        items(demo.tasks.filter { id == null || it.getString("id") == id }) { task ->
                                            val taskId = task.getString("id")
                                            ItemRow(task.getString("title"), task.getString("description"),
                                                dateLabel(task.getString("start_at"))) { open("tasks/$taskId") }
                                            if (id != null) TaskChats(taskId, task) { open("work/$it") }
                                        }
                                    }
                                    "docs" -> DocsScreen(client, id)
                                    "filer" -> {
                                        SectionTabs(route, fileSections(true), ::open)
                                        when (id) {
                                            "made" -> MadeShelf(store, ::open)
                                            "photos" -> Picture(client, "/api/aoidots/made/image/content", "確認した画像", false)
                                            else -> Box(Modifier.padding(horizontal = 12.dp)) {
                                                ItemRow("クリップ取り込み", "画面と変更したファイル") { open("filer/made") }
                                            }
                                        }
                                    }
                                    "apps" -> Box(Modifier.padding(horizontal = 12.dp)) { AppsScreen(client, ::open, id) }
                                    "settings" -> DemoSettings(::open)
                                    else -> GuestEmpty("見本では利用できません")
                                }
                            }
                        } })
                    }
                    InPlaceLayer(requireNotNull(LocalInPlace.current))
                }
                if (!WindowInsets.isImeVisible) PrimaryBar(section, ::open, asks = state.asks.size)
            }
        }
    }
}

@Composable
private fun DemoSettings(open: (String) -> Unit) {
    var selected by remember { mutableStateOf<SettingPage?>(null) }
    SettingsIndex(guest = false) {
        if (it == SettingPage.Apps) open("apps") else selected = it
    }
    selected?.let { page ->
        AlertDialog({ selected = null }, title = { Text(page.label) }, text = {
            Text(when (page) {
                SettingPage.Models -> "見本では、AoiDots、Codex、Antigravity などを依頼ごとに選べます。"
                SettingPage.Notifications -> "見本の通知は、通知を許可した端末にだけ届きます。"
                else -> "見本では端末やアカウントの設定を変更できません。"
            })
        }, confirmButton = { TextButton({ selected = null }) { Text("閉じる") } })
    }
}
