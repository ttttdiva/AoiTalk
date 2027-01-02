package com.aoitalk.mobile.settings

import androidx.compose.foundation.selection.toggleable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalView
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import androidx.compose.ui.window.Dialog
import androidx.compose.ui.window.DialogProperties
import androidx.compose.ui.window.DialogWindowProvider
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.aoitalk.mobile.*
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.launch

private enum class ModelPrompt { Save, Close, Change, Reload, Accept }

private class ModelEditor(val access: ModelAccess) {
    var data by mutableStateOf<ModelSettings?>(null)
    var draft by mutableStateOf<ModelDraft?>(null)
    var busy by mutableStateOf(false)
    var checked by mutableStateOf(false)
    var picking by mutableStateOf(false)
    var message by mutableStateOf<String?>(null)
    var pending by mutableStateOf<ModelUse?>(null)
    var conflict by mutableStateOf(false)
    var prompt by mutableStateOf<ModelPrompt?>(null)
    var next by mutableStateOf(ModelUse.Automation)
    val dirty get() = draft?.let { data?.draft(it.use) != it } == true

    fun change(use: ModelUse) {
        draft = data?.draft(use)
        message = null
        picking = false
    }

    fun edit(value: ModelDraft) {
        draft = value
        message = null
        picking = false
    }

    fun lock() {
        checked = false
        picking = false
        prompt = null
    }

    suspend fun work(action: suspend () -> Unit) {
        if (busy) return
        busy = true
        message = null
        try {
            action()
        } catch (e: CancellationException) {
            throw e
        } catch (_: SaveUnconfirmed) {
            pending = draft?.use
        } catch (e: Exception) {
            if (e is RequestError && e.status in setOf(401, 403)) {
                data = null
                draft = null
                lock()
            }
            if (e is RequestError && e.status in setOf(409, 412)) {
                conflict = true
                message = e.detail?.let(::safeNotice) ?: "サーバーの設定が変更されました。編集内容は未保存です。"
            } else {
                message = failureMessage(e)
            }
        } finally {
            busy = false
        }
    }

    suspend fun reload(accept: Boolean = false) = work {
        val read = access.read(accept)
        val use = read.pending ?: read.reconciled ?: draft?.use ?: ModelUse.Automation
        if (read.pending == null || data == null) {
            data = read.settings
            draft = read.settings.draft(use)
        }
        pending = read.pending
        conflict = false
        checked = true
        picking = false
        if (read.reconciled != null) message = "保存した内容とサーバーの設定が一致しました。"
    }

    suspend fun resume() {
        if (data == null) reload()
        else work {
            access.authorize()
            checked = true
        }
    }

    suspend fun submit() = work {
        val original = requireNotNull(data)
        val change = requireNotNull(draft)
        if (!checked || pending != null || conflict || !dirty) return@work
        val saved = access.save(original, change)
        data = saved
        draft = saved.draft(change.use)
        message = change.use.label + "を保存しました。"
    }
}

@Composable
internal fun ModelSelection(client: AuthenticatedClient, close: () -> Unit) {
    if (client.role != "admin") return
    val scope = rememberCoroutineScope()
    val online by client.online.collectAsStateWithLifecycle()
    val permission by client.permissionRevision.collectAsStateWithLifecycle()
    var accepted by remember(client) { mutableLongStateOf(permission) }
    val editor = remember(client, accepted) { ModelEditor(ModelAccess(client, client.account.sessionVersion)) }
    val lifecycle by LocalLifecycleOwner.current.lifecycle.currentStateFlow.collectAsState()
    val active = online && lifecycle == Lifecycle.State.RESUMED && accepted == permission
    LaunchedEffect(editor, active) {
        editor.lock()
        if (active) editor.resume()
    }
    fun leave() {
        when {
            editor.busy -> Unit
            editor.picking -> editor.picking = false
            editor.dirty && accepted == permission -> editor.prompt = ModelPrompt.Close
            else -> close()
        }
    }
    fun requestReload() {
        if (editor.busy) return
        when {
            editor.pending != null -> scope.launch { editor.reload() }
            editor.dirty -> editor.prompt = ModelPrompt.Reload
            else -> scope.launch { editor.reload() }
        }
    }
    val show = active && editor.checked
    com.aoitalk.mobile.InPlace(null, ::leave, bar = false, scroll = false) {
        (LocalView.current.parent as? DialogWindowProvider)?.window?.let { SystemBarContrast(it) }
        Surface(Modifier.fillMaxSize(), color = MaterialTheme.colorScheme.background) {
            Box(Modifier.safeDrawingPadding().imePadding(), contentAlignment = Alignment.TopCenter) {
                Column(Modifier.widthIn(max = 720.dp).fillMaxSize().padding(horizontal = 16.dp),
                    verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                        TextButton(::leave, enabled = !editor.busy) { Text("戻る") }
                        Heading(if (editor.picking) "モデルを選択" else "用途別モデル", Modifier.weight(1f))
                        if (show && !editor.picking) {
                            TextButton(::requestReload, enabled = !editor.busy) {
                                Text(if (editor.pending != null) "結果を照合" else "再読込")
                            }
                        }
                    }
                    HorizontalDivider()
                    if (editor.busy) LinearProgressIndicator(Modifier.fillMaxWidth())
                    if (!show) {
                        Notice(when {
                            !online && editor.pending != null -> "オフライン・保存結果未確認"
                            !online -> "オンラインでのみ設定を確認できます。"
                            accepted != permission -> "権限が変わりました。管理者の本人確認が必要です。"
                            else -> editor.message ?: "管理者の権限を確認しています。"
                        })
                        if (online && !editor.busy) {
                            OutlinedButton({
                                if (accepted != permission) accepted = permission else scope.launch { editor.resume() }
                            }) { Text("再確認") }
                        }
                    } else {
                        val data = editor.data
                        val draft = editor.draft
                        if (data != null && draft != null) {
                            if (editor.picking) {
                                ModelPicker(data, draft, editor::edit)
                            } else {
                                val editable = !editor.busy && !editor.conflict && editor.pending == null
                                if (editable) {
                                    OptionPicker("用途", draft.use.wire, ModelUse.entries.map { it.wire to it.label }) { value ->
                                        val selected = ModelUse.entries.first { it.wire == value }
                                        if (draft.use != selected) {
                                            if (editor.dirty) {
                                                editor.next = selected
                                                editor.prompt = ModelPrompt.Change
                                            } else editor.change(selected)
                                        }
                                    }
                                } else Text(draft.use.label, style = MaterialTheme.typography.titleMedium)
                                Notice(editor.message)
                                if (editor.pending != null) {
                                    Notice("保存結果が不明です。")
                                    OutlinedButton({ editor.prompt = ModelPrompt.Accept }, enabled = !editor.busy) {
                                        Text("最新の設定を採用")
                                    }
                                }
                                ModelOrder(data, draft, editable, editor::edit, { editor.picking = true }, Modifier.weight(1f))
                                HorizontalDivider()
                                Row(Modifier.fillMaxWidth().padding(bottom = 8.dp),
                                    verticalAlignment = Alignment.CenterVertically,
                                    horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                                    Text(when {
                                        editor.pending != null -> "結果未確認"
                                        editor.dirty -> "未保存"
                                        else -> "サーバー共通"
                                    },
                                        Modifier.weight(1f), style = MaterialTheme.typography.labelLarge)
                                    Button({ editor.prompt = ModelPrompt.Save }, enabled = editable && editor.dirty) {
                                        Text("変更内容を確認")
                                    }
                                }
                            }
                        }
                    }
                }
            }
        }
        when (val prompt = editor.prompt) {
            null -> Unit
            ModelPrompt.Save -> if (show) ConfirmModels(
                requireNotNull(editor.data), requireNotNull(editor.draft),
                cancel = { editor.prompt = null },
                save = { editor.prompt = null; scope.launch { editor.submit() } },
            )
            else -> {
                val forget = prompt == ModelPrompt.Accept
                val unresolved = prompt == ModelPrompt.Close && editor.pending != null
                Confirm(
                    when {
                        forget -> "未確認の変更を再送せず、サーバーの現在の設定を使いますか？"
                        unresolved -> "保存結果が未確認です。照合用の記録を残して閉じますか？"
                        else -> "保存していない変更を破棄しますか？"
                    },
                    when {
                        forget -> "最新を採用"
                        unresolved -> "閉じる"
                        else -> "破棄"
                    },
                    { editor.prompt = null },
                ) {
                    editor.prompt = null
                    when (prompt) {
                        ModelPrompt.Close -> close()
                        ModelPrompt.Change -> editor.change(editor.next)
                        ModelPrompt.Reload, ModelPrompt.Accept -> scope.launch { editor.reload(accept = forget) }
                    }
                }
            }
        }
    }
}

@Composable
private fun ModelPicker(data: ModelSettings, draft: ModelDraft, update: (ModelDraft) -> Unit) {
    var query by remember { mutableStateOf("") }
    val choices = remember(data, draft, query) {
        val current = draft.project?.choice?.key
        val disabled = data.catalog.options.filter { it.disabled && it.choice.key == current }
        (disabled + data.choices(draft)).filter { option ->
            option.label.contains(query.trim(), true) || option.choice.key.contains(query.trim(), true)
        }
    }
    Text(draft.use.label, style = MaterialTheme.typography.titleMedium)
    TextFieldLine("モデル名・提供元で絞り込み", query, { query = it })
    if (choices.isEmpty()) Notice("選択できるモデルはありません。")
    LazyColumn(Modifier.fillMaxWidth()) {
        items(choices, key = { it.choice.key }) { option ->
            if (option.disabled) {
                ItemRow(option.label, option.choice.key, MODEL_DISABLED, wrapText = true)
                return@items
            }
            val analysis = draft.use == ModelUse.Summary && option.character && option.choice.price == ModelPrice.Local
            ItemRow(option.label, option.choice.key, option.choice.price.label + if (analysis) "　状態分析に対応" else "", wrapText = true) {
                update(data.pick(draft, option))
            }
        }
    }
}

internal fun analysisDescription(data: ModelSettings, draft: ModelDraft): String {
    val first = draft.firstLocal
    if (first < 0) return "状態分析は利用できません。要約モデル（ローカル／無料枠）が必要です。"
    val key = draft.order[first].key
    val ready = data.catalog.options.any {
        !it.disabled && it.character && it.choice.price == ModelPrice.Local && it.choice.key == key
    }
    return if (ready) "キャラクターの状態分析　" + (first + 1) + " 番目の " + key
    else "先頭のローカル候補 " + key + " は状態分析の利用条件を確認できません。"
}

@Composable
private fun ModelOrder(
    data: ModelSettings, draft: ModelDraft, editable: Boolean, edit: (ModelDraft) -> Unit,
    choose: () -> Unit, modifier: Modifier,
) {
    val available = remember(data, draft) { data.choices(draft).isNotEmpty() }
    val catalog = data.catalog
    key(draft.use) {
        LazyColumn(modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            if (draft.use == ModelUse.Automation) {
                item {
                    Text("現在の設定", style = MaterialTheme.typography.labelLarge)
                    Text(catalog.project.description(catalog))
                    if (draft.project != data.catalog.project) {
                        Notice("変更後")
                        val project = requireNotNull(draft.project)
                        Text(project.description(catalog), style = MaterialTheme.typography.titleMedium)
                    }
                    if (data.catalog.locked) Notice("専用モデルの提供元　サーバー固定")
                }
                item {
                    OutlinedButton(choose, enabled = editable && available) { Text("専用モデルを選択") }
                    if (!available) Notice("利用可能な専用モデルがありません。")
                }
                val inherited = data.inherit()
                if (inherited != null && inherited != draft.project) item {
                    Text("継承先　" + inherited.choice!!.description(catalog))
                    OutlinedButton({ edit(ModelDraft(draft.use, inherited)) }, enabled = editable) { Text("継承に戻す") }
                }
            } else {
                item {
                    Text("上から順に使用します。")
                    if (draft.use == ModelUse.Summary) Notice(analysisDescription(data, draft))
                    if (draft.order.isEmpty()) {
                        Notice("既定の選択")
                    }
                }
                itemsIndexed(draft.order) { index, route ->
                    Text((index + 1).toString() + ". " + route.description(catalog), style = MaterialTheme.typography.titleSmall)
                    if (!route.pool && !catalog.disabled(route.key) && data.catalog.options.none {
                            data.routeAllowed(it) && it.choice.key == route.key && it.choice.price == route.price
                        }) Notice("追加候補外")
                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        fun control(verb: String) = Modifier.semantics {
                            contentDescription = (index + 1).toString() + "番目の候補を" + verb
                        }
                        TextButton({ edit(draft.move(index, index - 1)) }, control("上へ"),
                            enabled = editable && index > 0) { Text("上へ") }
                        TextButton({ edit(draft.move(index, index + 1)) }, control("下へ"),
                            enabled = editable && index < draft.order.lastIndex) { Text("下へ") }
                        TextButton({ edit(draft.remove(index)) }, control("外す"), enabled = editable) { Text("外す") }
                    }
                    HorizontalDivider()
                }
                item {
                    OutlinedButton(choose, enabled = editable && available) { Text("候補を追加") }
                    if (!available) {
                        Notice("追加できる候補がありません。")
                    }
                }
            }
        }
    }
}

private fun ModelDraft.summary(catalog: ModelCatalog) = project?.description(catalog) ?: order.mapIndexed { index, row ->
    (index + 1).toString() + ". " + row.description(catalog)
}.joinToString("\n").ifBlank { "既定の選択" }

@Composable
private fun ConfirmModels(data: ModelSettings, draft: ModelDraft, cancel: () -> Unit, save: () -> Unit) {
    val billingCheck = draft.paid || draft.project == null && draft.order.isEmpty()
    var approved by remember(draft) { mutableStateOf(false) }
    AlertDialog(
        onDismissRequest = cancel,
        title = { Text("サーバー共通の" + draft.use.label + "を変更しますか？") },
        text = {
            Column(Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Text("変更前", style = MaterialTheme.typography.labelLarge)
                Text(data.draft(draft.use).summary(data.catalog))
                Text("変更後", style = MaterialTheme.typography.labelLarge, color = MaterialTheme.colorScheme.primary)
                Text(draft.summary(data.catalog))
                if (draft.use == ModelUse.Summary) Text(analysisDescription(data, draft))
                if (billingCheck) {
                    Row(Modifier.fillMaxWidth().toggleable(approved, role = Role.Checkbox) { approved = it }.heightIn(min = 48.dp),
                        verticalAlignment = Alignment.CenterVertically) {
                        Checkbox(approved, null)
                        Text("有料の経路が使われる可能性を確認しました。")
                    }
                }
            }
        },
        confirmButton = { Button(save, enabled = !billingCheck || approved) { Text("保存") } },
        dismissButton = { TextButton(cancel) { Text("編集に戻る") } },
    )
}
