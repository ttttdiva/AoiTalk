package com.aoitalk.mobile

import androidx.activity.compose.BackHandler
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import kotlinx.coroutines.flow.drop
import org.json.JSONObject

internal fun granted(project: JSONObject, actor: String, role: String, permission: String): Boolean =
    role == "admin" || (actor.isNotBlank() && actor == project.stringOrNull("owner_id")) ||
        project.optJSONObject("membership")?.optJSONObject("permissions")?.opt(permission) == true

internal fun permittedProjects(rows: List<JSONObject>, actor: String, role: String): List<JSONObject> =
    rows.filter { row ->
        val membership = row.optJSONObject("membership")
        val read = membership?.optJSONObject("permissions")?.opt("read")
        row.stringOrNull("id") != null && row.isNull("deleted_at") &&
            (granted(row, actor, role, "read") || (read != false && row.opt("is_participating") != false))
    }.distinctBy { it.text("id") }

internal fun projectSpaceLabel(project: JSONObject, spaces: Map<String, String>): String {
    val id = project.stringOrNull("space_id") ?: return "スペースなし"
    return "スペース " + (spaces[id] ?: id)
}

internal suspend fun MobileClient.spaceNames(): Map<String, String> = try {
    get("/api/spaces", cache = true).rows("spaces").associate { it.text("id") to it.text("name") }
} catch (e: Exception) {
    if (e is kotlinx.coroutines.CancellationException) throw e
    emptyMap()
}

@Composable
internal fun Projects(client: MobileClient, open: (String) -> Unit, initialId: String? = null) {
    val selected by client.projectId.collectAsStateWithLifecycle()
    val space by client.spaceId.collectAsStateWithLifecycle()
    var detail by rememberSaveable { mutableStateOf(initialId) }
    var creating by rememberSaveable { mutableStateOf(false) }
    val scope = space.orEmpty()
    // An opened project moves the header to itself; closing it brings the header back.
    var before by remember { mutableStateOf<Pair<String?, String?>?>(null) }
    LaunchedEffect(client, detail) {
        val id = detail ?: return@LaunchedEffect
        if (before == null) before = client.projectId.value to client.spaceId.value
        client.followProject(id)
        client.projectId.drop(1).collect { detail = it; before = null }
    }
    var search by rememberSaveable { mutableStateOf("") }
    val action = rememberAction(client)
    val revision by client.permissionRevision.collectAsStateWithLifecycle()
    var spaces by remember(client, revision) { mutableStateOf(emptyMap<String, String>()) }
    LaunchedEffect(client, revision, action.revision) { spaces = client.spaceNames() }
    var projects by remember(client, revision) { mutableStateOf<List<JSONObject>?>(null) }
    var failure by remember(client, revision) { mutableStateOf<String?>(null) }
    LaunchedEffect(client, revision, action.revision) {
        try {
            projects = permittedProjects(client.get("/api/projects", cache = true).rows("projects"), client.userId, client.role)
            failure = null
        } catch (cancel: kotlinx.coroutines.CancellationException) {
            throw cancel
        } catch (error: Exception) {
            failure = failureMessage(error)
        }
    }
    val rows = projects.orEmpty()
    val named = rows.associateBy { it.text("id") }
    if (creating) {
        ProjectForm(client, null, { creating = false }) { created ->
            creating = false
            detail = created
            action.refresh()
        }
        return
    }
    detail?.let { id ->
        ProjectDetail(client, id, spaces, named, {
            before?.let { (project, space) ->
                if (client.projectId.value == id) action.run { client.selectProject(project, space) }
            }
            before = null
            detail = null
            action.refresh()
        }, { detail = it }, open)
        return
    }
    var completed by rememberSaveable { mutableStateOf(false) }
    val state = rememberBoard(client, scope, action.revision)
    LaunchedEffect(state.missing) {
        if (state.missing && scope.isNotEmpty()) action.run { client.selectProject(null, null) }
    }
    val board = state.board
    val shown = boardProjects(rows, board, scope, search, completed)
    val closed = rows.count { it.optBoolean("is_completed") && (scope.isEmpty() || (it.stringOrNull("space_id") ?: NO_SPACE) == scope) }
    Column(Modifier.fillMaxSize()) {
        ToolRow("プロジェクト", "＋ 作成") { creating = true }
        ActionStatus(action)
        LazyColumn {
            item("scope") {
                TextButton({ action.refresh() }) { Text("再取得") }
                BoardNotice(state)
                Notice(failure)
            }
            if (board != null) item("conflicts") {
                ConflictList(client, board, board.open, named, scope, { action.refresh() }) { detail = it }
            }
            item("search") { TextFieldLine("プロジェクト・作業を検索", search, { search = it }) }
            if (shown.isEmpty() && projects != null) item("empty") { Notice("該当するプロジェクトはありません。") }
            items(shown, key = { it.text("id") }) { project ->
                val id = project.text("id")
                BoardProject(client, project, state, when {
                    id == selected -> "選択中"
                    project.optBoolean("is_completed") -> "完了"
                    project.opt("is_participating") == false -> "参照先"
                    scope.isEmpty() -> spaces[project.stringOrNull("space_id")]
                    !granted(project, client.userId, client.role, "write") -> "読み取り専用"
                    else -> null
                }, { detail = id }, { open("tasks/$it") }) { action.refresh() }
            }
            if (closed > 0 && search.isBlank()) item("completed") {
                TextButton({ completed = !completed }) {
                    Text(if (completed) "完了したプロジェクトを隠す" else "完了したプロジェクト ${closed}件を表示")
                }
            }
        }
    }
}

@Composable
private fun ProjectForm(client: MobileClient, project: JSONObject?, close: () -> Unit, saved: (String?) -> Unit) {
    val action = rememberAction()
    var name by rememberSaveable { mutableStateOf(project?.label("name").orEmpty()) }
    var purpose by rememberSaveable { mutableStateOf("") }
    var description by rememberSaveable { mutableStateOf(project?.label("description").orEmpty()) }
    var join by rememberSaveable { mutableStateOf(project?.optBoolean("allow_join_requests") == true) }
    var space by rememberSaveable { mutableStateOf(project?.stringOrNull("space_id") ?: client.spaceId.value) }
    BackHandler { if (!action.busy) close() }
    Sheet {
        ToolRow(if (project == null) "プロジェクトを作成" else "プロジェクト情報", "キャンセル", close)
        TextFieldLine("名前", name, { name = it }, enabled = !action.busy)
        if (project == null) TextFieldLine("目的（1文）", purpose, { purpose = it.take(120) }, enabled = !action.busy)
        TextFieldLine("説明", description, { description = it }, lines = 4, enabled = !action.busy)
        if (project == null) Load(client, fetch = { client.get("/api/spaces", cache = true).rows("spaces") }) { choices ->
            OptionPicker("スペース", space.orEmpty(), listOf("" to "指定なし") +
                choices.map { it.text("id") to it.text("name") }) { space = it.ifBlank { null } }
        }
        Row(verticalAlignment = Alignment.CenterVertically) {
            Checkbox(join, { join = it }, enabled = !action.busy)
            Text("参加申請を受け付ける")
        }
        ActionStatus(action)
        Button({
            action.run {
                val data = JSONObject()
                if (name.trim() != project?.stringOrNull("name")) data.put("name", name.trim())
                if (description != project?.label("description")) data.put("description", description)
                if (join != project?.optBoolean("allow_join_requests")) data.put("allow_join_requests", join)
                val response = if (project == null) {
                    if (space != null) data.put("space_id", space)
                    if (purpose.isNotBlank()) data.put("project_metadata", JSONObject().put("purpose", purpose.trim()))
                    client.send("POST", "/api/projects", data)
                } else client.send("PATCH", "/api/projects/" + segment(project.text("id")), data)
                saved(response.obj().optJSONObject("project")?.stringOrNull("id"))
            }
        }, enabled = !action.busy && name.isNotBlank()) { Text("保存") }
    }
}

@Composable
private fun ProjectDetail(
    client: MobileClient, id: String, spaces: Map<String, String>, projects: Map<String, JSONObject>,
    close: () -> Unit, show: (String) -> Unit, navigate: (String) -> Unit,
) {
    val action = rememberAction(id)
    val path = "/api/projects/" + segment(id)
    var editing by remember { mutableStateOf(false) }
    var saves by remember(id) { mutableIntStateOf(0) }
    var movedFrom by remember(id) { mutableStateOf<String?>(null) }
    var tab by rememberSaveable(id) { mutableStateOf("members") }
    BackHandler { close() }
    Load(id, action.revision, fetch = { client.get(path, cache = true) }) { result ->
        val project = result.obj().optJSONObject("project") ?: result.obj()
        if (editing) {
            ProjectForm(client, project, { editing = false }) { editing = false; action.refresh() }
            return@Load
        }
        val manage = !result.offline && granted(project, client.userId, client.role, "manage_members")
        val write = !result.offline && granted(project, client.userId, client.role, "write")
        Sheet {
            ToolRow("プロジェクト詳細", "戻る", close)
            OfflineHint(result.offline)
            Heading("プロジェクト " + project.text("name"))
            RelatedChats(projectId = id, open = { navigate("work/$it") })
            Text(projectSpaceLabel(project, spaces), color = MaterialTheme.colorScheme.primary)
            val scope = project.stringOrNull("space_id") ?: NO_SPACE
            val state = rememberBoard(client, scope, saves)
            // The project was given another space after it was read. Read it once more.
            LaunchedEffect(state.missing) {
                if (state.missing && movedFrom != scope) {
                    movedFrom = scope
                    action.refresh()
                }
            }
            val board = state.board
            BoardNotice(state)
            Text("目的", style = MaterialTheme.typography.titleSmall)
            PurposeLine(client, project, state) { saves++ }
            if (board != null) {
                Text("直近でやること", style = MaterialTheme.typography.titleSmall)
                NextTasks(client, project, board, { navigate("tasks/$it") }, { saves++ }) { action.refresh() }
                val conflicts = board.ofProject(id)
                if (conflicts.isNotEmpty()) ConflictList(client, board, conflicts, projects, scope, { saves++ }, show)
            }
            Text(project.label("description"))
            if (!result.offline && granted(project, client.userId, client.role, "manage_settings")) {
                TextButton({ editing = true }) { Text("名前・説明を編集") }
            }
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                listOf("tasks" to "タスク", "docs" to "Docs", "filer" to "ファイル").forEach { destination ->
                    OutlinedButton({
                        action.run {
                            client.selectProject(id, project.stringOrNull("space_id"))
                            navigate(destination.first)
                        }
                    }, enabled = !action.busy) { Text(destination.second) }
                }
            }
            HorizontalDivider()
            ActionStatus(action)
            val tabs = listOf("members" to "メンバー", "tags" to "タグ") +
                if (manage || project.optBoolean("allow_join_requests")) listOf("requests" to "参加申請") else emptyList()
            OptionPicker("表示", tab, tabs) { tab = it }
            when (tab) {
                "members" -> Members(client, path, manage, action)
                "tags" -> Tags(client, path, write, action)
                "requests" -> JoinRequests(client, path, manage, !result.offline, action)
            }
        }
    }
}

private val roles = listOf("viewer" to "閲覧者", "member" to "メンバー", "admin" to "管理者")

@Composable
private fun Members(client: MobileClient, path: String, manage: Boolean, action: Action) {
    var target by remember { mutableStateOf<JSONObject?>(null) }
    var name by rememberSaveable { mutableStateOf("") }
    var role by rememberSaveable { mutableStateOf("member") }
    var confirm by remember { mutableStateOf(false) }
    val endpoint = "$path/members"
    target?.let { person ->
        val userPath = "$endpoint/" + segment(person.text("user_id"))
        if (confirm) Confirm("このメンバーを外しますか？", "外す", { confirm = false }) {
            action.run { client.send("DELETE", userPath); action.refresh() }
        }
    }
    if (manage) {
        if (target == null) TextFieldLine("追加するユーザー名", name, { name = it })
        else Notice(target?.label("username", "display_name") ?: "選択中のメンバー")
        OptionPicker("権限", role, roles) { role = it }
        Row {
            Button({
                action.run {
                    val data = JSONObject().put("role", role)
                    val person = target
                    if (person == null) client.send("POST", endpoint, data.put("username", name.trim()))
                    else client.send("PATCH", "$endpoint/" + segment(person.text("user_id")), data)
                    action.refresh()
                }
            }, enabled = !action.busy && (target != null || name.isNotBlank())) {
                Text(if (target == null) "追加" else "変更")
            }
            if (target != null) {
                TextButton({ confirm = true }) { Text("外す") }
                TextButton({ target = null; role = "member" }) { Text("取消") }
            }
        }
    }
    Load(endpoint, action.revision, fetch = { client.get(endpoint, cache = true).rows("members") }) { rows ->
        rows.forEach { person ->
            val user = person.optJSONObject("user") ?: person
            val title = user.label("display_name", "username").ifBlank { "メンバー" }
            val currentRole = person.stringOrNull("role")
            ItemRow(title, roles.find { it.first == currentRole }?.second ?: currentRole,
                onClick = if (manage && currentRole != "owner" && person.stringOrNull("user_id") != client.userId) {
                    { target = person; role = currentRole ?: "member" }
                } else null)
        }
    }
}

@Composable
private fun Tags(client: MobileClient, path: String, write: Boolean, action: Action) {
    var name by rememberSaveable { mutableStateOf("") }
    if (write) {
        TextFieldLine("タグ名", name, { name = it })
        Button({
            action.run {
                client.send("POST", "$path/tags", JSONObject().put("name", name.trim()))
                action.refresh()
            }
        }, enabled = name.isNotBlank() && !action.busy) { Text("タグを追加") }
    }
    Load(path, action.revision, fetch = { client.get("$path/tags", cache = true).rows("tags") }) { tags ->
        if (tags.isEmpty()) Notice("タグはありません。")
        tags.forEach { ItemRow(it.label("name")) }
    }
}

@Composable
private fun JoinRequests(client: MobileClient, path: String, manage: Boolean, online: Boolean, action: Action) {
    val endpoint = "$path/join-requests"
    var note by rememberSaveable { mutableStateOf("") }
    if (!manage) {
        TextFieldLine("申請メッセージ", note, { note = it }, 3)
        Button({
            action.run {
                client.send("POST", endpoint, JSONObject().put("message", note))
                action.refresh("申請しました。")
            }
        }, enabled = !action.busy && online) { Text("参加を申請") }
        return
    }
    Load(endpoint, action.revision, fetch = { client.get(endpoint).rows("requests") }) { rows ->
        if (rows.isEmpty()) Notice("参加申請はありません。")
        rows.forEach { row ->
            ItemRow(row.optJSONObject("user")?.label("display_name", "username") ?: "参加申請",
                row.stringOrNull("message"))
            Row {
                for ((key, label) in listOf("approve" to "承認", "reject" to "却下")) {
                    OutlinedButton({
                        action.run {
                            val input = JSONObject()
                            if (key == "approve") input.put("role", "member")
                            client.send("POST", "$endpoint/" + segment(row.text("id")) + "/$key", input)
                            action.refresh()
                        }
                    }, enabled = !action.busy && online) { Text(label) }
                }
            }
        }
    }
}
