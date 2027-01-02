package com.aoitalk.mobile.character

import androidx.activity.compose.BackHandler
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.aoitalk.mobile.*
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.launch

@Composable
fun CharacterMemoryScreen(
    client: MobileClient,
    initialSession: String?,
    initialCharacter: String?,
    onMessage: ((String, String) -> Unit)? = null,
    close: () -> Unit,
) {
    val online by client.online.collectAsStateWithLifecycle()
    val permission by client.permissionRevision.collectAsStateWithLifecycle()
    val project by client.projectId.collectAsStateWithLifecycle()
    val space by client.spaceId.collectAsStateWithLifecycle()
    val lifecycle by LocalLifecycleOwner.current.lifecycle.currentStateFlow.collectAsState()
    val foreground = lifecycle == Lifecycle.State.RESUMED
    BackHandler(onBack = close)
    // Intentionally no rememberSaveable, disk cache, clipboard or restored drafts.
    // Re-enter through the owner API after every loss of visibility.
    key(client, client.scope, client.server, client.userId, project, space, initialSession, initialCharacter) {
        var accepted by remember { mutableLongStateOf(permission) }
        var denied by remember { mutableStateOf(false) }
        if (!online || !foreground || accepted != permission || denied) {
            Column(Modifier.fillMaxSize().padding(horizontal = 12.dp)) {
                ToolRow("キャラクターの記憶", "閉じる", close)
                Notice(when {
                    !online -> "オンラインで本人確認後に表示します。端末に記録は残しません。"
                    !foreground -> "会話の権限を確認します。"
                    else -> "会話の所有者とアクセス権を確認できません。表示内容を消去しました。"
                })
                if (online && foreground) OutlinedButton({
                    denied = false
                    accepted = permission
                }) { Text("権限を再確認") }
            }
        } else {
            val engine = remember(permission) { Engine(client) }
            val session = initialSession?.takeIf(::validId)
            var selected by remember { mutableStateOf(session) }
            var chosenTitle by remember { mutableStateOf<String?>(null) }
            var person by remember { mutableStateOf<Persona?>(null) }
            var automatic by remember { mutableStateOf(true) }
            val current = selected
            fun up() {
                when {
                    person != null -> { automatic = false; person = null }
                    current != null -> { selected = null; chosenTitle = null; automatic = true }
                    else -> close()
                }
            }
            BackHandler { up() }
            val subject = person
            Column(Modifier.fillMaxSize().padding(horizontal = 12.dp)) {
                if (subject == null || current == null) {
                    ToolRow("キャラクターの記憶", "閉じる", close)
                    Text("所有者　" + client.username, style = MaterialTheme.typography.labelMedium)
                }
                if (current == null) {
                    Conversations(engine) {
                        selected = it.id
                        chosenTitle = it.title
                        automatic = true
                    }
                } else if (subject == null) {
                    ToolRow(chosenTitle ?: "この会話の話者", "会話を選ぶ", ::up)
                    Load(current, engine, fetch = { engine.people(current) }) { people ->
                        val match = preselect(people, initialCharacter)
                        LaunchedEffect(match, automatic) {
                            if (automatic && match != null) person = match
                        }
                        if (people.isEmpty()) Notice("この会話には利用できるロールプレイの話者がいません。")
                        else if (initialCharacter != null && match == null) Notice("指定した話者がいません。この会話の話者を選んでください。")
                        LazyColumn {
                            items(people, key = { it.id }) { candidate ->
                                ItemRow(candidate.name, candidate.slug) { person = candidate }
                            }
                        }
                    }
                } else {
                    key(current, subject.id) {
                        Inspector(engine, current, subject, client.username, chosenTitle, ::up, close, { denied = true }, onMessage)
                    }
                }
            }
        }
    }
}

@Composable
private fun Conversations(engine: Engine, choose: (Conversation) -> Unit) {
    var search by remember { mutableStateOf("") }
    var offset by remember { mutableIntStateOf(0) }
    var previous by remember { mutableStateOf<List<Int>>(emptyList()) }
    TextFieldLine("この一覧から会話名・話者を検索", search, { search = it })
    Load(engine, offset, fetch = { engine.sessions(offset) }) { page ->
        val visible = page.items.filter { it.title.contains(search.trim(), true) || it.slug.contains(search.trim(), true) }
        LazyColumn(Modifier.fillMaxSize()) {
            if (visible.isEmpty()) item { Notice("この一覧に該当する本人の会話はありません。") }
            items(visible, key = { it.id }) { conversation ->
                ItemRow(conversation.title, conversation.slug, if (conversation.group) "グループ" else "個人") {
                    choose(conversation)
                }
            }
            item {
                Buttons {
                    if (previous.isNotEmpty()) TextButton({
                        offset = previous.last()
                        previous = previous.dropLast(1)
                    }) { Text("前へ") }
                    if (page.next != null) TextButton({
                        previous = previous + offset
                        offset = page.next
                    }) { Text("次へ") }
                }
            }
        }
    }
}

@Composable
internal fun Buttons(content: @Composable RowScope.() -> Unit) {
    Row(Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()),
        horizontalArrangement = Arrangement.spacedBy(6.dp), verticalAlignment = Alignment.CenterVertically,
        content = content)
}

private enum class Tab(val label: String) { State("現在の状態"), Sources("出典と訂正"), Policy("記憶と人格の設定") }

@Composable
private fun Inspector(
    engine: Engine, session: String, person: Persona, actor: String, title: String?,
    people: () -> Unit, close: () -> Unit, deny: () -> Unit, onMessage: ((String, String) -> Unit)?,
) {
    var counter by remember { mutableIntStateOf(0) }
    var tab by remember { mutableStateOf(Tab.State) }
    var focusSource by remember { mutableStateOf<String?>(null) }
    val scope = rememberCoroutineScope()
    Load(engine, session, person, counter, fetch = {
        try { engine.read(session, person) }
        catch (failure: RequestError) {
            if (failure.status in setOf(401, 403, 404)) deny()
            throw failure
        }
    }) { initial ->
        var data by remember(initial) { mutableStateOf(initial) }
        var busy by remember { mutableStateOf(false) }
        var notice by remember { mutableStateOf<String?>(null) }
        var refreshRequired by remember { mutableStateOf(false) }
        var editing by remember { mutableStateOf<ObservationEditor?>(null) }
        var confirm by remember { mutableStateOf<Change.Forget?>(null) }
        var policyDirty by remember { mutableStateOf(false) }
        var pendingNavigation by remember { mutableStateOf<(() -> Unit)?>(null) }
        fun navigate(operation: () -> Unit) {
            if (busy) return
            if (policyDirty) pendingNavigation = operation else operation()
        }
        fun save(change: Change) {
            if (busy || refreshRequired || policyDirty && change !is Change.Settings) return
            busy = true
            notice = null
            val current = data
            scope.launch {
                try {
                    data = engine.apply(current, change)
                    policyDirty = false
                    editing = null
                    notice = if (change === Change.Analyze) "分析を反映しました。" else "変更を保存しました。"
                } catch (cancelled: CancellationException) {
                    throw cancelled
                } catch (error: Exception) {
                    if (error is RequestError && error.status in setOf(401, 403, 404)) {
                        deny()
                        return@launch
                    }
                    refreshRequired = error !is RequestError || error.status !in setOf(400, 422, 429) || change === Change.Analyze
                    notice = when {
                        error is RequestError && error.status == 409 ->
                            "会話や設定が更新されたか、現在の応答を分析できません。再取得して確認してください。"
                        change === Change.Analyze -> "分析を完了できません。再取得し、状態を確認してください。"
                        refreshRequired -> "保存結果を確認できません。再送せず、最新の状態を取得してください。"
                        else -> failureMessage(error)
                    }
                } finally {
                    busy = false
                }
            }
        }
        BackHandler { navigate(close) }
        val locked = busy || refreshRequired
        val status = when (data.status) {
            "running" -> "分析中"
            "completed" -> "分析済み"
            "failed" -> "分析失敗"
            else -> "待機中"
        }
        Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
            Text(data.person.name, Modifier.weight(1f), style = MaterialTheme.typography.titleMedium)
            TextButton({ navigate(people) }, enabled = !busy) { Text("話者") }
            TextButton({ navigate { counter++ } }, enabled = !busy) { Text("再取得") }
            TextButton({ navigate(close) }, enabled = !busy) { Text("閉じる") }
        }
        Text(listOfNotNull(actor, title, if (data.engine == "vellium") "Vellium" else "従来のエンジン", if (data.policy.enabled) {
            if (data.policy.present) "有効・在席" else "有効・不在"
        } else "無効", status, "出典 " + data.origins.size + " 件").joinToString(" ・ "),
            style = MaterialTheme.typography.labelMedium, maxLines = 2)
        Buttons {
            for (option in Tab.entries) FilterChip(tab == option, {
                if (tab != option) navigate {
                    tab = option
                    focusSource = null
                }
            }, { Text(option.label) }, enabled = !busy)
        }
        if (busy) LinearProgressIndicator(Modifier.fillMaxWidth())
        Notice(notice)
        when {
            tab == Tab.Policy -> key(data.generation) {
                PolicyForm(data, locked, { policyDirty = it }) { policy, source -> save(Change.Settings(policy, source)) }
            }
            !data.policy.enabled -> {
                Notice("この会話では主観の記録を使いません。無効化以前の履歴は残ります。")
                OutlinedButton({ tab = Tab.Policy }) { Text("記録方法を設定") }
            }
            tab == Tab.Sources -> Sources(data, locked, focusSource,
                { editing = it }, { confirm = it }, ::save, onMessage)
            // Vellium keeps its own state; show the same summary as the Web state screen.
            data.engine == "vellium" -> VelliumState(data, locked, { save(Change.Analyze) }, onMessage)
            else -> SubjectState(data, locked, { save(Change.Analyze) }) {
                focusSource = it
                tab = Tab.Sources
            }
        }
        pendingNavigation?.let { operation ->
            Confirm("未保存の設定を破棄しますか？", "破棄", { pendingNavigation = null }) {
                policyDirty = false
                operation()
            }
        }
        confirm?.let { change ->
            Confirm(if (change.origin.forgotten) "この出典の記憶を復元しますか？"
                else "この出典と関連する観察を応答から外しますか？ 元の発言は残ります。",
                if (change.origin.forgotten) "復元" else "忘れる", { confirm = null }) { save(change) }
        }
        editing?.let { target ->
            ObservationForm(target, busy, refreshRequired, notice, { editing = null }, ::save)
        }
    }
}
