package com.aoitalk.mobile.chat

import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.background
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.selection.selectableGroup
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.draw.scale
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.saveable.rememberSaveableStateHolder
import com.aoitalk.mobile.WorkspaceHeaderActions
import com.aoitalk.mobile.operations.ModelPolicy
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.aoitalk.mobile.MobileClient
import com.aoitalk.mobile.ProtocolError
import com.aoitalk.mobile.modelDisabled
import com.aoitalk.mobile.modelLabel
import com.aoitalk.mobile.stringOrNull
import com.aoitalk.mobile.work.labelWeight
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import org.json.JSONArray
import org.json.JSONObject
import java.time.Instant

@Composable
internal fun DeskScreen(desk: Desk, client: MobileClient, onNavigate: (String) -> Unit, initialId: String?) {
    val state by desk.view.collectAsStateWithLifecycle()
    val pending by desk.queue.pending.collectAsStateWithLifecycle()
    val storage by desk.queue.warning.collectAsStateWithLifecycle()
    val ready by desk.queue.ready.collectAsStateWithLifecycle()
    val online by client.online.collectAsStateWithLifecycle()
    val store = com.aoitalk.mobile.work.LocalWorkHost.current?.store
    var tab by rememberSaveable(client.scope, initialId) {
        mutableIntStateOf(when (initialId) {
            "timeline", "running" -> 1
            "settings" -> 2
            else -> if (initialId == null && store?.overview?.open == true) 1 else 0
        })
    }
    // Rotation rebuilds the desk, so the retained overview remembers that it was open.
    SideEffect { store?.overview?.open = tab == 1 && initialId == null }
    androidx.activity.compose.BackHandler(tab == 1 && initialId == null) { tab = 0 }
    var confirmReset by remember { mutableStateOf(false) }
    val waiting = remember(state.lines) { waitingForDots(state.lines) }
    val picker = rememberLauncherForActivityResult(ActivityResultContracts.OpenMultipleDocuments()) { desk.attach(it) }
    val modes = rememberDeskModes(client, online, tab == 2)
    val stateHolder = rememberSaveableStateHolder()
    val settings = remember(client) { DeskConfiguration() }
    val saving = rememberCoroutineScope()
    val connection = when {
        !online -> "オフライン"
        state.connected -> "接続中"
        state.error != null -> "接続エラー"
        state.id != null -> "再接続中"
        else -> "接続を準備中"
    }
    val canReset = online && !state.reset && state.id != null && pending.none { it.state == Delivery.SENDING }
    WorkspaceHeaderActions(
        items = buildList {
            if (tab == 1 && store != null) add("再読み込み" to { store.overview.reload++; store.refresh() })
            else if (!state.busy) add("再読み込み" to { desk.retry() })
            if (canReset) add("新しい会話" to { confirmReset = true })
        },
        dirty = settings.dirty || settings.busy || modes.saving,
        subtitle = connection + if (state.streams.isNotEmpty() || waiting > 0) "・生成中…" else "",
    )
    LaunchedEffect(state.id, waiting, state.connected, online) {
        while (online && !state.connected && waiting > 0) {
            delay(7500)
            desk.refresh()
        }
    }
    Column(Modifier.fillMaxSize()) {
        Row(Modifier.fillMaxWidth().selectableGroup().background(MaterialTheme.colorScheme.surface)) {
            listOf("会話", "タイムライン", "設定")
                .forEachIndexed { index, label ->
                    val selected = tab == index
                    Column(Modifier.weight(labelWeight(label)).selectable(selected, role = Role.Tab, onClick = { tab = index })) {
                        Box(Modifier.fillMaxWidth().heightIn(min = 48.dp), contentAlignment = Alignment.Center) {
                            Text(label, style = MaterialTheme.typography.labelLarge, maxLines = 2,
                                overflow = TextOverflow.Ellipsis, fontWeight = if (selected) FontWeight.SemiBold else FontWeight.Normal,
                                color = if (selected) deskBlue() else MaterialTheme.colorScheme.onSurfaceVariant)
                        }
                        HorizontalDivider(thickness = 2.dp,
                            color = if (selected) deskBlue() else MaterialTheme.colorScheme.surface)
                    }
                }
        }
        if (state.busy || state.reset) LinearProgressIndicator(Modifier.fillMaxWidth())
        if (tab == 0) {
            Notice(state.error ?: if (state.offline) "オフライン・端末保存分" else null, desk::refresh, error = !state.offline)
            Notice(state.socketError, desk::retry)
            Notice(state.modelError)
            Notice(storage, desk.queue::retryStorage)
            PermissionStrip(state.requests, state.connected, desk::respond)
            val questions = store?.state?.collectAsStateWithLifecycle()?.value?.asks.orEmpty().filter { it.place == "desk" }
            if (store != null && questions.isNotEmpty()) {
                Column(Modifier.heightIn(max = 220.dp).verticalScroll(rememberScrollState()).padding(horizontal = 12.dp)) {
                    questions.forEach { question ->
                        key(question.id) { com.aoitalk.mobile.work.Question(store, question, onNavigate) }
                    }
                }
            }
        }
        stateHolder.SaveableStateProvider(tab) {
            when (tab) {
                0 -> {
                    key(state.id) {
                        Feed(Modifier.weight(1f).fillMaxWidth(), state.lines, state.visiblePending(pending), desk.queue, "あなた",
                            "AoiDots", state.streams,
                            when {
                                state.id == null && state.error == null -> "会話を取得しています"
                                else -> null
                            }, onRestore = desk::restore, onOpen = onNavigate,
                            client = client, threadId = state.id, online = online, reactions = desk.reactions,
                            onWorkRuleUpdated = desk::updateWorkRule)
                    }
                    if (waiting > 0 && online) Working(state, desk::stop)
                    Editor(state.draft, desk::draft, ready && state.id != null && !state.reset && !state.attaching,
                        if (online) "AoiDots に話しかける…" else "オフライン",
                        action = if (online) "送信" else "送信待ちに入れる",
                        readOnly = state.id == null || state.reset,
                        beforeSend = {
                            DeskModelPicker(state.models, online && state.id != null && !state.reset && !state.choosing,
                                desk::loadModels, desk::chooseModel)
                        },
                        client = client,
                        online = online,
                        sessionId = state.id,
                        filled = state.files.isNotEmpty(),
                        above = { DeskFiles(client, state, desk::detach) },
                        attach = desk::attach,
                        beforeText = {
                            IconButton({ picker.launch(arrayOf("*/*")) },
                                Modifier.size(48.dp).semantics { contentDescription = "ファイルを添付" },
                                enabled = online && state.id != null && !state.reset && !state.attaching) { ChatGlyph("plus", 20.dp) }
                        }) { desk.send() }
                }
                1 -> if (store != null) com.aoitalk.mobile.work.WorkTimeline(store, client.scope, initialId, onNavigate)
                2 -> DeskSettings(client, online, modes, settings, saving)
            }
        }
    }
    if (confirmReset) Ask("新しい会話を始めますか？",
        "未送信の内容は下書きに戻せます。仕事のチャットはそのまま続きます。", "始める",
        { confirmReset = false }, desk::reset)
}

/** What the reply is doing, for how long, and the way to stop it. */
@Composable
private fun Working(state: DeskState, stop: () -> Unit) {
    val since = remember(state.lines) { waitingSince(state.lines) }
    var now by remember { mutableStateOf(Instant.now()) }
    LaunchedEffect(Unit) { while (true) { delay(1000); now = Instant.now() } }
    val seconds = since?.let { (now.epochSecond - it.epochSecond).coerceAtLeast(0) }
    Row(Modifier.fillMaxWidth().padding(start = 14.dp, end = 6.dp), verticalAlignment = Alignment.CenterVertically) {
        Note((state.doing ?: if (state.streams.isEmpty()) "考えています" else "返事を書いています") +
            seconds?.let { "　" + it / 60 + ":" + (it % 60).toString().padStart(2, '0') }.orEmpty(), Modifier.weight(1f))
        TextButton(stop, enabled = !state.stopping) { Text("停止") }
    }
}

@Composable
private fun DeskFiles(client: MobileClient, state: DeskState, detach: (Attachment) -> Unit) {
    if (state.files.isEmpty() && !state.attaching) return
    Row(Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()).padding(horizontal = 8.dp),
        horizontalArrangement = Arrangement.spacedBy(6.dp), verticalAlignment = Alignment.CenterVertically) {
        for (file in state.files) DraftAttachment(client, file, null, { detach(file) }) {
            InputChip(false, { detach(file) },
                label = { Text(file.name, Modifier.widthIn(max = 180.dp), maxLines = 1, overflow = TextOverflow.Ellipsis) },
                trailingIcon = { ChatGlyph("close", 14.dp) },
                modifier = Modifier.semantics { contentDescription = file.name + "を外す" })
        }
        if (state.attaching) {
            CircularProgressIndicator(Modifier.size(20.dp), strokeWidth = 2.dp)
            state.uploadPercent?.let { Note("$it%") }
        }
    }
}

private class DeskConfiguration {
    val sections = listOf("fastsh-settings","context-settings","control-plane").map { DeskSection(it) }
    val dirty get() = sections.any { it.changes.length() > 0 }
    val busy get() = sections.any { it.busy }
    var refresh by mutableIntStateOf(0)
}

private class DeskSection(val target: String) {
    var source by mutableStateOf<JSONObject?>(null)
    var changes by mutableStateOf(JSONObject())
    var loading by mutableStateOf(false)
    var busy by mutableStateOf(false)
    var message by mutableStateOf<String?>(null)
    var error by mutableStateOf<String?>(null)
    var version = 0L
    fun edit(key: String, value: Any) {
        changes = JSONObject(changes.toString()).put(key,value)
        message = null
        error = null
    }
}

@Composable
private fun DeskSettings(client: MobileClient, online: Boolean, modes: DeskModes,
                         config: DeskConfiguration, scope: kotlinx.coroutines.CoroutineScope) {
    var policy by rememberSaveable(client.scope) { mutableStateOf<String?>(null) }
    policy?.let { selected ->
        Column(Modifier.fillMaxSize().padding(horizontal = 12.dp)) {
            ModelPolicy(client, { policy = null }, selected, modes)
        }
        return
    }
    var advanced by rememberSaveable { mutableStateOf(false) }
    val active = config.sections.filter { advanced || it.target != "control-plane" }
    for (part in active) {
        val target = part.target
        LaunchedEffect(client, online, config.refresh, target) {
            if (part.busy || !online) return@LaunchedEffect
            val key = ++part.version
            part.loading = true
            part.error = null
            try {
                val data = client.get("/api/aoidots/$target").obj().checked()
                if (key == part.version) part.source = data
            } catch (e: Exception) {
                if (e is CancellationException) throw e
                if (key == part.version) {
                    part.source = null
                    part.error = description(e)
                }
            } finally {
                if (key == part.version) part.loading = false
            }
        }
    }
    fun apply(part: DeskSection) {
        val target = part.target
        val snapshot = part.source ?: return
        if (part.busy || part.loading || !client.online.value ||
            snapshot.opt(if (target == "fastsh-settings") "can_edit" else "can_update") != true) return
        val patch = if (target == "context-settings") contextPatch(part.changes) else part.changes
        if (patch == null || patch.length() == 0) {
            part.error = "入力範囲を確認してください。"
            return
        }
        part.busy = true
        part.message = null
        part.error = null
        val key = ++part.version
        scope.launch {
            try {
                val saved = client.send("PATCH", "/api/aoidots/$target", patch).obj().checked()
                val values = if (target == "context-settings") saved.getJSONObject("settings") else saved
                for (field in patch.keys()) {
                    val savedKey = when (field) {
                        "model_id" -> "configured_model_id"
                        "enabled" -> "configured_enabled"
                        else -> field
                    }
                    if (field == "roles") {
                        if (saved.optJSONArray("roles") == null || saved.strings("roles").toSet() != patch.strings("roles").toSet()) throw ProtocolError()
                    } else if (!values.has(savedKey) || values.opt(savedKey)?.toString() != patch.opt(field)?.toString()) throw ProtocolError()
                }
                if (key == part.version) {
                    part.source = saved
                    part.changes = JSONObject()
                    part.message = "設定を保存しました。"
                    if (target == "control-plane") modes.reload++
                }
            } catch (e: Exception) {
                if (e is CancellationException) throw e
                if (key == part.version) part.error = description(e)
            } finally {
                if (key == part.version) part.busy = false
            }
        }
    }
    Column(Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(horizontal = 16.dp, vertical = 12.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp)) {
        ModeBar(modes, online)
        TextButton({ config.refresh++; modes.reload++ }, enabled = online && !config.busy && !modes.saving,
            modifier = Modifier.align(Alignment.CenterHorizontally)) { Text("再取得") }
        if (client.role == "admin") {
            HorizontalChoices {
                for ((label,target) in listOf("利用モデル" to "利用モデル", "プロバイダー" to "プロバイダー",
                    "自動モデル選出" to "選出ルール", "候補一覧" to "候補一覧",
                    "モデル評価" to "モデル評価", "期間限定の優先設定" to "優先設定")) {
                    OutlinedButton({ policy = target }, enabled = online && !config.busy && !modes.saving) { Text(label) }
                }
            }
        }
        if (!online) Note("オフラインのため設定を取得・保存できません。")
        for (part in active) {
            val target = part.target
            val context = target == "context-settings"
            val shell = target == "fastsh-settings"
            val snapshot = part.source
            val editable = snapshot?.opt(if (shell) "can_edit" else "can_update") == true
            val enabled = online && editable && !part.busy && !part.loading
            Heading(when (target) {
                "context-settings" -> "窓口のコンテキストとキャッシュ"
                "fastsh-settings" -> "fastsh"
                else -> "管理処理に使用するモデル"
            })
            if (part.loading || part.busy) LinearProgressIndicator(Modifier.fillMaxWidth())
            Notice(part.error)
            part.message?.let { Note(it) }
            if (snapshot == null) continue
            if (!editable && !shell) Note("閲覧のみ")
            if (context) {
                val values = snapshot.optJSONObject("settings") ?: continue
                for ((key, field) in deskNumbers) {
                    val raw = if (part.changes.has(key)) part.changes.textValue(key) else if (values.isNull(key)) "" else values.get(key).toString()
                    Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
                        Text(field.title, style = MaterialTheme.typography.titleSmall)
                        if (!editable) {
                            Text(raw.ifBlank { "Auto" }, Modifier.fillMaxWidth()
                                .background(MaterialTheme.colorScheme.surfaceVariant, MaterialTheme.shapes.small)
                                .padding(horizontal = 9.dp, vertical = 8.dp),
                                style = MaterialTheme.typography.bodyMedium, color = MaterialTheme.colorScheme.onSurfaceVariant)
                        } else OutlinedTextField(raw, { part.edit(key,it) }, modifier = Modifier.fillMaxWidth(),
                            singleLine=true, placeholder={Text("Auto")}, isError=!field.valid(raw), enabled=enabled,
                            keyboardOptions=KeyboardOptions(keyboardType=KeyboardType.Number))
                        if (!field.valid(raw)) {
                            val range = if (field.max == Long.MAX_VALUE) "${field.min}以上" else "${field.min}〜${field.max}"
                            Notice("入力範囲外（$range）")
                        }
                    }
                }
                for ((field,title,options) in listOf(
                    Triple("cache_reuse","キャッシュ再利用",listOf("auto" to "自動","off" to "しない")),
                    Triple("cache_retention","キャッシュ保持",listOf("auto" to "自動","short" to "短期","long" to "長期")))) {
                    Text(title,style=MaterialTheme.typography.titleSmall)
                    HorizontalChoices {
                        for ((value, name) in options) FilterChip(
                            (part.changes.stringOrNull(field) ?: values.stringOrNull(field)) == value,
                            { part.edit(field, value) }, label = { Text(name) }, enabled = enabled)
                    }
                }
            } else if (shell) {
                SwitchRow("fastsh を使用する", snapshot.optBoolean("configured_enabled"), enabled) {
                    part.edit("enabled", it)
                    apply(part)
                }
                Note("実効設定　" + if (snapshot.opt("enabled") == true) "有効" else "無効")
                Note(if (snapshot.opt("available") == true) "利用可能 （" + snapshot.textValue("version") + "）" else "利用不可")
                if (!snapshot.isNull("env_override")) Note("設定元　環境変数")
                if (!editable) Note("閲覧のみ")
            } else {
                val changes = part.changes
                val mode = changes.stringOrNull("mode") ?: snapshot.textValue("mode")
                HorizontalChoices {
                    listOf("cloud" to "クラウド","local" to "ローカル").forEach { (key,title) ->
                        FilterChip(mode == key,{part.edit("mode",key)},label={Text(title)},enabled=enabled)
                    }
                }
                if (mode == "local") {
                    Note("稼働状態　" + (snapshot.controlRuntimeLabel() ?: "不明"))
                    val selected = changes.stringOrNull("model_id") ?: snapshot.stringOrNull("configured_model_id")
                    snapshot.children("models").forEach { model ->
                        val current = selected == model.opt("id")
                        if (model.modelDisabled && !current) return@forEach
                        Row(verticalAlignment=Alignment.CenterVertically) {
                            RadioButton(current, { part.edit("model_id", model.requiredStr("id")) },
                                enabled = enabled && !model.modelDisabled)
                            Text(model.requiredStr("label").modelLabel(model.modelDisabled))
                        }
                    }
                    SwitchRow("待機中もモデルを維持",changes.optBoolean("keep_warm",snapshot.optBoolean("keep_warm")),enabled) {
                        part.edit("keep_warm",it)
                    }
                    SwitchRow("利用できないときはクラウドを使用",changes.optBoolean("cloud_fallback",snapshot.optBoolean("cloud_fallback")),enabled) {
                        part.edit("cloud_fallback",it)
                    }
                    val roles = (if (changes.has("roles")) changes else snapshot).strings("roles")
                    SwitchRow("窓口で使用","desk" in roles,enabled) { part.edit("roles",JSONArray(if (it) listOf("desk") else emptyList<String>())) }
                }
                if (snapshot.opt("adult_routing_enabled") is Boolean) {
                    SwitchRow("成人向けの専用経路",changes.optBoolean("adult_routing_enabled",snapshot.optBoolean("adult_routing_enabled")),enabled) {
                        part.edit("adult_routing_enabled",it)
                    }
                }
            }
            if (editable && (!shell || part.changes.length() > 0)) Row(horizontalArrangement=Arrangement.spacedBy(8.dp)) {
                TextButton({ part.changes = JSONObject(); part.error = null; part.message = null },
                    enabled=enabled && part.changes.length()>0) { Text("変更を取り消す") }
                Button({ apply(part) },enabled=enabled && part.changes.length()>0 &&
                    (!context || contextPatch(part.changes) != null)) { Text("設定を保存") }
            }
        }
        TextButton({ advanced = !advanced }) { Text(if (advanced) "処理先の詳細を閉じる" else "処理先の詳細") }
        if (client.role != "admin") TextButton({ policy = "優先設定" }, enabled = online && !config.busy) { Text("自分の優先設定") }
    }
}

private data class ContextField(val title:String, val min:Long = 1, val max:Long = Long.MAX_VALUE) {
    fun valid(raw:String) = raw.isBlank() || raw.all { it in '0'..'9' } && raw.toLongOrNull()?.let { it in min..max } == true
}

private val deskNumbers = linkedMapOf(
    "max_output_tokens" to ContextField("出力上限 (tokens)"),
    "context_window_tokens" to ContextField("コンテキスト窓 (tokens)", 1024, 1050000),
    "compaction_percent" to ContextField("圧縮開始 (%)", 1, 100),
    "retain_history_tokens" to ContextField("圧縮後に残す履歴 (tokens)"),
    "cache_min_prefix_tokens" to ContextField("キャッシュ対象の最小入力 (tokens)"),
)

internal fun contextPatch(draft: JSONObject): JSONObject? {
    val patch=JSONObject()
    for (key in draft.keys()) {
        val field=deskNumbers[key]
        if (field!=null) {
            val raw=draft.textValue(key)
            if (!field.valid(raw)) return null
            patch.put(key,raw.toLongOrNull() ?: JSONObject.NULL)
        } else if (key=="cache_reuse" && draft.opt(key) in setOf("auto","off") ||
            key=="cache_retention" && draft.opt(key) in setOf("auto","short","long")) patch.put(key,draft.get(key))
        else return null
    }
    return patch
}

@Composable
internal fun SwitchRow(label: String, selected: Boolean, enabled: Boolean, change: (Boolean) -> Unit) {
    Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
        Text(label, Modifier.weight(1f))
        Switch(selected, change, enabled = enabled, modifier = Modifier.scale(.78f), colors = deskSwitchColors())
    }
}
