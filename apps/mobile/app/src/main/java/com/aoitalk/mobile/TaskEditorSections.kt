package com.aoitalk.mobile

import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.luminance
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import org.json.JSONArray
import org.json.JSONObject
import java.time.ZoneId

internal val reminderPresets = listOf(5 to "5分前", 15 to "15分前", 30 to "30分前", 60 to "1時間前", 1440 to "1日前")
private val frequencies = listOf("" to "なし", "DAILY" to "毎日", "WEEKLY" to "毎週", "MONTHLY" to "毎月")

internal fun JSONObject.offsetsOf(key: String): List<Int> {
    val data = optJSONArray(key) ?: return emptyList()
    return List(data.length()) { data.optInt(it, -1) }.filter { it >= 0 }.distinct()
}

internal fun reminderSummaryLabel(enabled: Boolean, offsets: List<Int>): String {
    if (!enabled) return "オフ"
    if (offsets.isEmpty()) return "オン（デフォルト）"
    val labels = offsets.sorted().map { mins ->
        reminderPresets.firstOrNull { it.first == mins }?.second ?: "${mins}分前"
    }
    return "オン（" + labels.joinToString("・") + "）"
}

internal data class TaskExtras(
    val notifications: Boolean = true,
    val offsets: List<Int> = emptyList(),
    val tags: List<String> = emptyList(),
    val frequency: String = "",
    val interval: String = "1",
) {
    fun draft() = JSONObject().put("notifications", notifications).put("offsets", JSONArray(offsets))
        .put("tags", JSONArray(tags)).put("frequency", frequency).put("interval", interval)

    fun fields(changes: JSONObject, existing: JSONObject?) {
        if (existing == null || notifications != existing.optBoolean("notifications_enabled", true))
            changes.put("notifications_enabled", notifications)
        if (existing == null || offsets != existing.offsetsOf("reminder_offsets"))
            changes.put("reminder_offsets", JSONArray(offsets))
        if (existing == null) {
            changes.put("tag_ids", JSONArray(tags))
            if (frequency.isNotEmpty()) {
                val repeat = requireNotNull(interval.toIntOrNull())
                require(repeat >= 1 && frequencies.any { it.first == frequency })
                require(!changes.isNull("start_at") && !changes.isNull("end_at"))
                changes.put("recurrence_rrule", "FREQ=$frequency;INTERVAL=$repeat")
                    .put("recurrence_timezone", ZoneId.systemDefault().id)
            }
        }
    }

    companion object {
        fun read(saved: JSONObject): TaskExtras {
            val tags = saved.optJSONArray("tags") ?: JSONArray()
            return TaskExtras(saved.optBoolean("notifications", true), saved.offsetsOf("offsets"),
                List(tags.length()) { tags.getString(it) }, saved.optString("frequency"), saved.optString("interval", "1"))
        }
    }
}

@Composable
internal fun TaskChoice(
    label: String, value: String, values: List<Pair<String, String>>, enabled: Boolean,
    select: (String) -> Unit,
) {
    var expanded by remember { mutableStateOf(false) }
    val colors = MaterialTheme.colorScheme
    Box {
        Surface(
            onClick = { expanded = true },
            enabled = enabled,
            color = colors.surface,
            shape = MaterialTheme.shapes.small,
            border = BorderStroke(1.dp, colors.outlineVariant.copy(alpha = 0.7f)),
            modifier = Modifier.widthIn(max = 220.dp).heightIn(min = 44.dp),
        ) {
            val selected = values.firstOrNull { it.first == value }?.second
            Row(
                Modifier.padding(horizontal = 12.dp, vertical = 8.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                Text(
                    if (selected != null) "$label: $selected" else label,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                    style = MaterialTheme.typography.bodySmall,
                    color = if (enabled) colors.onSurface else colors.onSurface.copy(alpha = 0.38f),
                )
                Text(
                    "▾",
                    style = MaterialTheme.typography.labelSmall,
                    color = colors.onSurfaceVariant,
                )
            }
        }
        AoiDropdownMenu(
            expanded = expanded,
            onDismissRequest = { expanded = false },
            entries = values.map { (id, title) ->
                AoiMenuEntry(
                    label = title,
                    selected = value == id,
                    enabled = enabled,
                    onClick = { select(id) },
                )
            },
        )
    }
}

@Composable
internal fun TaskStatusChoice(
    label: String,
    value: String,
    enabled: Boolean,
    select: (String) -> Unit,
) {
    var expanded by remember { mutableStateOf(false) }
    val colors = MaterialTheme.colorScheme
    val selected = taskStates.firstOrNull { it.first == value || (value == "todo" && it.first == "open") }?.second
    val dotColor = taskStatusColor(value)
    Box {
        Surface(
            onClick = { expanded = true },
            enabled = enabled,
            color = if (enabled) dotColor.copy(alpha = 0.12f) else colors.surfaceVariant,
            shape = MaterialTheme.shapes.small,
            border = BorderStroke(
                1.dp,
                if (enabled) dotColor.copy(alpha = 0.35f) else colors.outlineVariant.copy(alpha = 0.5f),
            ),
            modifier = Modifier.widthIn(max = 220.dp).heightIn(min = 44.dp),
        ) {
            Row(
                Modifier.padding(horizontal = 12.dp, vertical = 8.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                Box(
                    Modifier
                        .size(9.dp)
                        .background(
                            if (enabled) dotColor else dotColor.copy(alpha = 0.38f),
                            androidx.compose.foundation.shape.CircleShape,
                        ),
                )
                Text(
                    if (selected != null) "$label: $selected" else label,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                    style = MaterialTheme.typography.bodySmall,
                    fontWeight = FontWeight.Medium,
                    color = if (enabled) colors.onSurface else colors.onSurface.copy(alpha = 0.38f),
                )
                Text(
                    "▾",
                    style = MaterialTheme.typography.labelSmall,
                    color = colors.onSurfaceVariant,
                )
            }
        }
        AoiDropdownMenu(
            expanded = expanded,
            onDismissRequest = { expanded = false },
            entries = taskStatusMenuEntries(
                currentStatus = value,
                enabled = enabled,
                onSelect = select,
            ),
        )
    }
}

@Composable
internal fun TaskProjectChoice(
    label: String,
    value: String,
    spaces: List<JSONObject>,
    projects: List<JSONObject>,
    enabled: Boolean,
    fullWidth: Boolean = false,
    select: (String) -> Unit,
) {
    var expanded by remember { mutableStateOf(false) }
    val colors = MaterialTheme.colorScheme
    val selectedProject = projects.firstOrNull { it.text("id") == value }
    val selectedName = selectedProject?.label("name")
    val selectedSpace = selectedProject?.stringOrNull("space_id")?.let { sid ->
        spaces.firstOrNull { it.stringOrNull("id") == sid }
    }
    val selectedSpaceName = selectedSpace?.label("name")?.takeIf { it.isNotBlank() }
    val defaultColor = colors.outline
    val dotColor = selectedProject?.let { proj ->
        parseScopeColor(proj.stringOrNull("color"))
            ?: parseScopeColor(selectedSpace?.stringOrNull("color"))
    }
    Box(modifier = if (fullWidth) Modifier.fillMaxWidth() else Modifier) {
        if (fullWidth) {
            Surface(
                onClick = { expanded = true },
                enabled = enabled,
                color = colors.surface,
                shape = MaterialTheme.shapes.medium,
                border = BorderStroke(1.dp, colors.outlineVariant.copy(alpha = 0.7f)),
                modifier = Modifier.fillMaxWidth().heightIn(min = 52.dp),
            ) {
                Row(
                    Modifier.fillMaxWidth().padding(horizontal = 14.dp, vertical = 10.dp),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(10.dp),
                ) {
                    Box(
                        Modifier
                            .size(10.dp)
                            .background(
                                dotColor ?: defaultColor.copy(alpha = 0.5f),
                                androidx.compose.foundation.shape.CircleShape,
                            ),
                    )
                    Column(
                        Modifier.weight(1f),
                        verticalArrangement = Arrangement.spacedBy(2.dp),
                    ) {
                        Text(
                            selectedSpaceName ?: label,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                            style = MaterialTheme.typography.labelSmall,
                            color = colors.onSurfaceVariant,
                        )
                        Text(
                            selectedName?.takeIf { it.isNotBlank() } ?: "未選択",
                            maxLines = 2,
                            overflow = TextOverflow.Ellipsis,
                            style = MaterialTheme.typography.bodyMedium,
                            fontWeight = FontWeight.Medium,
                            color = if (enabled) colors.onSurface else colors.onSurface.copy(alpha = 0.38f),
                        )
                    }
                    Text(
                        "▾",
                        style = MaterialTheme.typography.titleSmall,
                        color = colors.onSurfaceVariant,
                    )
                }
            }
        } else {
            Surface(
                onClick = { expanded = true },
                enabled = enabled,
                color = colors.surface,
                shape = MaterialTheme.shapes.small,
                border = BorderStroke(1.dp, colors.outlineVariant.copy(alpha = 0.7f)),
                modifier = Modifier.widthIn(max = 220.dp).heightIn(min = 44.dp),
            ) {
                Row(
                    Modifier.padding(horizontal = 12.dp, vertical = 8.dp),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(6.dp),
                ) {
                    if (dotColor != null) {
                        Box(
                            Modifier
                                .size(8.dp)
                                .background(dotColor, androidx.compose.foundation.shape.CircleShape),
                        )
                    }
                    Text(
                        if (!selectedName.isNullOrBlank()) "$label: $selectedName" else label,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                        style = MaterialTheme.typography.bodySmall,
                    )
                    Text(
                        "▾",
                        style = MaterialTheme.typography.labelSmall,
                        color = colors.onSurfaceVariant,
                    )
                }
            }
        }
        AoiDropdownMenu(
            expanded = expanded,
            onDismissRequest = { expanded = false },
            searchable = true,
            searchPlaceholder = "プロジェクトを検索",
            entries = hierarchicalProjectMenuEntries(
                spaces = spaces,
                projects = projects,
                selectedProjectId = value.ifBlank { null },
                defaultColor = defaultColor,
                enabled = enabled,
                onSelect = { pid -> if (!pid.isNullOrBlank()) select(pid) },
            ),
        )
    }
}

@Composable
internal fun TaskDetailSection(
    title: String,
    count: Int? = null,
    expanded: Boolean,
    onToggle: () -> Unit,
    content: @Composable ColumnScope.() -> Unit,
) {
    val colors = MaterialTheme.colorScheme
    Surface(
        modifier = Modifier.fillMaxWidth(),
        shape = MaterialTheme.shapes.medium,
        color = colors.surface,
        border = BorderStroke(1.dp, colors.outlineVariant.copy(alpha = 0.7f)),
    ) {
        Column(Modifier.fillMaxWidth()) {
            Row(
                Modifier.fillMaxWidth()
                    .clickable(onClick = onToggle)
                    .padding(horizontal = 14.dp, vertical = 12.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                Text(title, style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.SemiBold)
                if (count != null && count > 0) {
                    Surface(
                        shape = MaterialTheme.shapes.extraSmall,
                        color = colors.secondaryContainer,
                    ) {
                        Text(
                            count.toString(),
                            Modifier.padding(horizontal = 6.dp, vertical = 1.dp),
                            style = MaterialTheme.typography.labelSmall,
                            color = colors.onSecondaryContainer,
                        )
                    }
                }
                Spacer(Modifier.weight(1f))
                Text(
                    if (expanded) "▴" else "▾",
                    style = MaterialTheme.typography.titleSmall,
                    color = colors.onSurfaceVariant,
                )
            }
            if (expanded) {
                HorizontalDivider(color = colors.outlineVariant.copy(alpha = 0.5f))
                Column(
                    Modifier.fillMaxWidth().padding(horizontal = 14.dp, vertical = 10.dp),
                    verticalArrangement = Arrangement.spacedBy(8.dp),
                    content = content,
                )
            }
        }
    }
}

@Composable
internal fun TaskTagChip(
    name: String,
    colorHex: String?,
    onRemove: (() -> Unit)? = null,
) {
    val colors = MaterialTheme.colorScheme
    val bg = colorHex?.let {
        runCatching { Color(android.graphics.Color.parseColor(it)) }.getOrNull()
    } ?: colors.secondaryContainer
    val fg = if (colorHex != null) {
        if (bg.luminance() > 0.25f) Color.Black else Color.White
    } else colors.onSecondaryContainer
    Surface(
        shape = MaterialTheme.shapes.small,
        color = bg,
        contentColor = fg,
    ) {
        Row(
            Modifier.padding(
                start = 8.dp,
                end = if (onRemove != null) 4.dp else 8.dp,
                top = 4.dp,
                bottom = 4.dp,
            ),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(4.dp),
        ) {
            Text(
                "#$name",
                style = MaterialTheme.typography.labelMedium,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
                modifier = Modifier.widthIn(max = 180.dp),
            )
            if (onRemove != null) {
                Text(
                    "×",
                    style = MaterialTheme.typography.labelLarge,
                    modifier = Modifier
                        .clickable(onClick = onRemove)
                        .padding(horizontal = 4.dp)
                        .semantics { contentDescription = "${name}タグを削除" },
                )
            }
        }
    }
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
internal fun TaskTagPickerDialog(
    client: MobileClient,
    projectId: String,
    selectedTagIds: List<String>,
    onToggleTag: (tagId: String, tagObj: JSONObject?) -> Unit,
    onDismiss: () -> Unit,
) {
    val online by client.online.collectAsStateWithLifecycle()
    val tagAction = rememberAction(projectId)
    var filter by remember { mutableStateOf("") }
    var newTagName by remember { mutableStateOf("") }

    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text("タグを編集", style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.SemiBold) },
        text = {
            Column(
                Modifier.fillMaxWidth().verticalScroll(rememberScrollState()),
                verticalArrangement = Arrangement.spacedBy(10.dp),
            ) {
                OutlinedTextField(
                    value = filter,
                    onValueChange = { filter = it },
                    modifier = Modifier.fillMaxWidth(),
                    label = { Text("タグを検索") },
                    singleLine = true,
                )
                Load(client, projectId, tagAction.revision, fetch = {
                    client.get("/api/projects/" + segment(projectId) + "/tags", cache = true).rows("tags")
                }) { tags ->
                    val filtered = tags.filter {
                        filter.isBlank() || it.label("name").contains(filter.trim(), ignoreCase = true)
                    }
                    if (filtered.isEmpty()) {
                        Text(
                            if (tags.isEmpty()) "このプロジェクトにはタグがありません" else "一致するタグがありません",
                            style = MaterialTheme.typography.bodySmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                    } else {
                        FlowRow(
                            Modifier.fillMaxWidth(),
                            horizontalArrangement = Arrangement.spacedBy(6.dp),
                            verticalArrangement = Arrangement.spacedBy(6.dp),
                        ) {
                            filtered.forEach { tag ->
                                val id = tag.stringOrNull("id") ?: return@forEach
                                val selected = id in selectedTagIds
                                FilterChip(
                                    selected = selected,
                                    onClick = { onToggleTag(id, tag) },
                                    label = { Text(tag.label("name")) },
                                )
                            }
                        }
                    }
                }
                HorizontalDivider()
                Row(
                    Modifier.fillMaxWidth(),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(6.dp),
                ) {
                    OutlinedTextField(
                        value = newTagName,
                        onValueChange = { newTagName = it.take(100) },
                        modifier = Modifier.weight(1f),
                        label = { Text("新しいタグを作成") },
                        singleLine = true,
                        enabled = !tagAction.busy,
                    )
                    Button(
                        onClick = {
                            val trimmed = newTagName.trim()
                            tagAction.run {
                                val created = client.send(
                                    "POST",
                                    "/api/projects/" + segment(projectId) + "/tags",
                                    JSONObject().put("name", trimmed),
                                ).obj()
                                val id = created.stringOrNull("id") ?: throw ProtocolError()
                                onToggleTag(id, created)
                                newTagName = ""
                                tagAction.refresh()
                            }
                        },
                        enabled = online && !tagAction.busy && newTagName.isNotBlank(),
                    ) { Text("追加") }
                }
                ActionStatus(tagAction)
            }
        },
        confirmButton = {
            TextButton(onClick = onDismiss) { Text("閉じる") }
        },
    )
}

@Composable
internal fun TaskAssigneePickerDialog(
    client: MobileClient,
    projectId: String,
    selectedUserIds: List<String>,
    onToggleUser: (userId: String, userObj: JSONObject?) -> Unit,
    onDismiss: () -> Unit,
) {
    var filter by remember { mutableStateOf("") }
    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text("担当者を選択", style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.SemiBold) },
        text = {
            Column(
                Modifier.fillMaxWidth().verticalScroll(rememberScrollState()),
                verticalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                OutlinedTextField(
                    value = filter,
                    onValueChange = { filter = it },
                    modifier = Modifier.fillMaxWidth(),
                    label = { Text("担当者を検索") },
                    singleLine = true,
                )
                Load(client, projectId, fetch = {
                    client.get("/api/projects/" + segment(projectId) + "/assignee-candidates", cache = true).rows("members")
                }) { members ->
                    val readable = members.mapNotNull { row ->
                        val user = row.optJSONObject("user") ?: row
                        val id = row.stringOrNull("user_id") ?: user.stringOrNull("id") ?: return@mapNotNull null
                        val name = user.label("display_name", "username").ifBlank { "名前未設定" }
                        Triple(id, name, JSONObject().put("user_id", id).put("display_name", name))
                    }.distinctBy { it.first }
                    val filtered = readable.filter {
                        filter.isBlank() || it.second.contains(filter.trim(), ignoreCase = true)
                    }
                    if (filtered.isEmpty()) {
                        Text("一致するメンバーがいません", style = MaterialTheme.typography.bodySmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant)
                    } else {
                        filtered.take(40).forEach { (id, label, obj) ->
                            val checked = id in selectedUserIds
                            Row(
                                Modifier.fillMaxWidth()
                                    .clickable { onToggleUser(id, obj) }
                                    .padding(vertical = 4.dp),
                                verticalAlignment = Alignment.CenterVertically,
                            ) {
                                Checkbox(checked = checked, onCheckedChange = { onToggleUser(id, obj) })
                                Text(label, style = MaterialTheme.typography.bodyMedium)
                            }
                        }
                    }
                }
            }
        },
        confirmButton = {
            TextButton(onClick = onDismiss) { Text("閉じる") }
        },
    )
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
internal fun TaskReminderDialog(
    notificationsEnabled: Boolean,
    offsets: List<Int>,
    onChange: (enabled: Boolean, offsets: List<Int>) -> Unit,
    onDismiss: () -> Unit,
) {
    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text("通知設定", style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.SemiBold) },
        text = {
            Column(
                Modifier.fillMaxWidth().verticalScroll(rememberScrollState()),
                verticalArrangement = Arrangement.spacedBy(10.dp),
            ) {
                Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                    Text("通知を有効にする", Modifier.weight(1f), style = MaterialTheme.typography.bodyMedium)
                    Switch(
                        checked = notificationsEnabled,
                        onCheckedChange = { onChange(it, offsets) },
                    )
                }
                Text("リマインダー時刻", style = MaterialTheme.typography.labelLarge)
                FlowRow(
                    horizontalArrangement = Arrangement.spacedBy(6.dp),
                    verticalArrangement = Arrangement.spacedBy(6.dp),
                ) {
                    val custom = offsets.filter { item -> reminderPresets.none { it.first == item } }
                        .map { it to "${it}分前" }
                    (reminderPresets + custom).forEach { (minutes, name) ->
                        val selected = minutes in offsets
                        FilterChip(
                            selected = selected,
                            onClick = {
                                val next = if (selected) offsets - minutes else (offsets + minutes).sorted()
                                onChange(notificationsEnabled, next)
                            },
                            label = { Text(name) },
                            enabled = notificationsEnabled,
                        )
                    }
                }
                if (offsets.isNotEmpty()) {
                    TextButton(
                        onClick = { onChange(notificationsEnabled, emptyList()) },
                        enabled = notificationsEnabled,
                    ) { Text("デフォルトに戻す") }
                }
            }
        },
        confirmButton = {
            TextButton(onClick = onDismiss) { Text("閉じる") }
        },
    )
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
internal fun TaskOptions(
    client: MobileClient, project: String?, value: TaskExtras,
    busy: Boolean, update: (TaskExtras) -> Unit, tagAction: Action,
) {
    val online by client.online.collectAsStateWithLifecycle()
    Text("通知", fontWeight = FontWeight.SemiBold, modifier = Modifier.padding(top = 8.dp))
    Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
        Text("通知を有効にする", Modifier.weight(1f), style = MaterialTheme.typography.bodyMedium)
        Switch(value.notifications, { update(value.copy(notifications = it)) }, enabled = !busy)
    }
    FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
        val custom = value.offsets.filter { item -> reminderPresets.none { it.first == item } }.map { it to "$it 分前" }
        (reminderPresets + custom).forEach { (minutes, name) ->
            val selected = minutes in value.offsets
            FilterChip(selected, {
                val next = if (selected) value.offsets - minutes else value.offsets + minutes
                update(value.copy(offsets = next.sorted()))
            }, { Text(name) }, enabled = !busy && value.notifications)
        }
    }
    Text("タグ", fontWeight = FontWeight.SemiBold)
    if (project == null) Notice("プロジェクトを選ぶとタグを設定できます。")
    else key(project) {
        var name by remember { mutableStateOf("") }
        Load(client, project, tagAction.revision, fetch = {
            client.get("/api/projects/" + segment(project) + "/tags", cache = true).rows("tags")
        }) { tags ->
            if (tags.isEmpty()) Text("タグなし", style = MaterialTheme.typography.bodySmall)
            FlowRow(
                Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.spacedBy(6.dp),
                verticalArrangement = Arrangement.spacedBy(4.dp),
            ) {
                tags.forEach { tag ->
                    val id = tag.stringOrNull("id") ?: return@forEach
                    val selected = id in value.tags
                    FilterChip(selected, {
                        update(value.copy(tags = if (selected) value.tags - id else value.tags + id))
                    }, { Text(tag.label("name")) }, enabled = !busy)
                }
            }
        }
        Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
            OutlinedTextField(name, { name = it.take(100) }, Modifier.weight(1f), label = { Text("新しいタグ") },
                singleLine = true, enabled = !busy)
            TextButton({
                tagAction.run {
                    val result = client.send("POST", "/api/projects/" + segment(project) + "/tags",
                        JSONObject().put("name", name.trim())).obj()
                    val id = result.stringOrNull("id") ?: throw ProtocolError()
                    if (result.stringOrNull("project_id") != project) throw ProtocolError()
                    update(value.copy(tags = (value.tags + id).distinct()))
                    name = ""
                    tagAction.refresh()
                }
            }, enabled = online && !busy && name.isNotBlank()) { Text("追加") }
        }
        ActionStatus(tagAction)
    }
    Text("繰り返し", fontWeight = FontWeight.SemiBold)
    FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
        frequencies.forEach { (key, label) ->
            FilterChip(value.frequency == key, { update(value.copy(frequency = key)) }, { Text(label) }, enabled = !busy)
        }
    }
    if (value.frequency.isNotEmpty()) {
        OutlinedTextField(value.interval, { valueText ->
            if (valueText.length <= 5 && valueText.all(Char::isDigit)) update(value.copy(interval = valueText))
        }, Modifier.widthIn(max = 180.dp), label = { Text("繰り返し間隔") }, enabled = !busy,
            isError = (value.interval.toIntOrNull() ?: 0) < 1, singleLine = true)
    }
}
