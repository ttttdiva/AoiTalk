package com.aoitalk.mobile

import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.selection.selectableGroup
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.luminance
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import java.time.LocalDate
import kotlinx.coroutines.CancellationException
import org.json.JSONObject

internal class HeaderState {
    var menu by mutableStateOf<List<String>>(emptyList())
    var invoke: (Int) -> Unit = {}
    var today: (() -> Unit)? = null
    var hasToday by mutableStateOf(false)
    var hidden by mutableStateOf(false)
    /** The 3D room fills the screen, without the space and project header. */
    var immersive by mutableStateOf(false)
    var taskCounts by mutableStateOf<TaskCountRequest?>(null)
    var subtitle by mutableStateOf<String?>(null)
    var overrideTitle by mutableStateOf<String?>(null)
    var onBack: (() -> Unit)? = null
    var hasBack by mutableStateOf(false)
    var onDiscard: (() -> Unit)? = null
    var dirty = false
    var owner: Any? = null
}

internal val CurrentHeader = staticCompositionLocalOf<HeaderState?> { null }

@Composable
internal fun WorkspaceHeaderActions(
    items: List<Pair<String, () -> Unit>>,
    today: (() -> Unit)? = null,
    dirty: Boolean = false,
    hideHeader: Boolean = false,
    immersive: Boolean = false,
    overrideTitle: String? = null,
    onBack: (() -> Unit)? = null,
    subtitle: String? = null,
    onDiscard: (() -> Unit)? = null,
) {
    val header = CurrentHeader.current ?: return
    val key = remember { Any() }
    DisposableEffect(header, key) {
        onDispose {
            if (header.owner === key) {
                header.owner = null
                header.menu = emptyList()
                header.invoke = {}
                header.today = null
                header.onDiscard = null
                header.dirty = false
                header.hasToday = false
                header.hidden = false
                header.immersive = false
                header.subtitle = null
                header.overrideTitle = null
                header.onBack = null
                header.hasBack = false
            }
        }
    }
    SideEffect {
        header.owner = key
        header.menu = items.map { it.first }
        header.invoke = { i -> items.getOrNull(i)?.second?.invoke() }
        header.today = today
        header.hasToday = today != null
        header.onDiscard = onDiscard
        header.dirty = dirty
        header.hidden = hideHeader
        header.immersive = immersive
        header.subtitle = subtitle
        header.overrideTitle = overrideTitle
        header.onBack = onBack
        header.hasBack = onBack != null
    }
}

@Composable
internal fun HeaderMenu(header: HeaderState) {
    var expanded by remember(header) { mutableStateOf(false) }
    if (header.hasToday) TextButton({ header.today?.invoke() }, contentPadding = PaddingValues(horizontal = 6.dp),
        modifier = Modifier.defaultMinSize(minWidth = 42.dp)) { Text("今日", fontSize = 13.sp) }
    if (header.menu.isNotEmpty()) Box {
        IconButton({ expanded = true }, Modifier.size(44.dp).semantics { contentDescription = "その他の操作" }) { Mark("more") }
        DropdownMenu(expanded, { expanded = false }) {
            header.menu.forEachIndexed { i, name ->
                DropdownMenuItem({ Text(name) }, onClick = { expanded = false; header.invoke(i) })
            }
        }
    }
}

internal fun workspaceColor(row: JSONObject?): Long? {
    val raw = row?.stringOrNull("color") ?: row?.optJSONObject("metadata")?.stringOrNull("color") ?: return null
    if (raw.length != 7 || raw[0] != '#' || raw.drop(1).any { it !in "0123456789abcdefABCDEF" }) return null
    return 0xff000000L or raw.substring(1).toLong(16)
}

/**
 * Text colour for a space/project row: the row colour blended toward white on
 * dark surfaces (toward black on light ones) until it stays readable, so the
 * label itself carries the colour instead of only the dot. Null when the row
 * has no colour, in which case the theme text colour is used.
 */
internal fun scopeTextColor(row: JSONObject?, dark: Boolean): Long? {
    val base = workspaceColor(row) ?: return null
    var r = ((base shr 16) and 0xff).toDouble()
    var g = ((base shr 8) and 0xff).toDouble()
    var b = (base and 0xff).toDouble()
    fun luminance() = (0.299 * r + 0.587 * g + 0.114 * b) / 255.0
    repeat(6) {
        if (dark && luminance() >= 0.52) return@repeat
        if (!dark && luminance() <= 0.38) return@repeat
        val target = if (dark) 255.0 else 0.0
        r += (target - r) * 0.28
        g += (target - g) * 0.28
        b += (target - b) * 0.28
    }
    return 0xff000000L or (r.toLong() shl 16) or (g.toLong() shl 8) or b.toLong()
}

/** One row of the scope dropdown, in display order. */
internal sealed interface ScopeMenuEntry {
    data object All : ScopeMenuEntry
    data class GroupHeader(val label: String) : ScopeMenuEntry
    data class SpaceRow(val row: JSONObject) : ScopeMenuEntry
    data class ProjectRow(val row: JSONObject) : ScopeMenuEntry
}

/**
 * Hierarchical scope menu order, mirroring the Web UI grouping: 全体 first,
 * then each space followed by its own projects (rendered indented), and
 * finally projects without a space under a スペースなし header. Spaces with
 * no projects are omitted, as before.
 *
 * Completed projects (is_completed, the 完了/closed state) and deleted
 * projects are not offered as a scope, matching the other project pickers.
 * Spaces have no archived/completed state, so a space only disappears when
 * all of its projects are filtered out. The currently selected project (and
 * space) stays listed even when completed, so the check mark and the anchor
 * label do not vanish from under the user; a kept completed project is
 * rendered with a （完了） suffix, as in the Web UI.
 */
internal fun scopeMenuEntries(
    spaces: List<JSONObject>, projects: List<JSONObject>,
    selectedProjectId: String? = null, selectedSpaceId: String? = null,
): List<ScopeMenuEntry> {
    val visible = projects.filter { row ->
        (selectedProjectId != null && row.stringOrNull("id") == selectedProjectId) ||
            (row.isNull("deleted_at") && row.opt("is_completed") != true)
    }
    val entries = mutableListOf<ScopeMenuEntry>(ScopeMenuEntry.All)
    val spaceIds = spaces.mapNotNull { it.stringOrNull("id") }.toSet()
    for (space in spaces) {
        val id = space.stringOrNull("id") ?: continue
        val own = visible.filter { it.stringOrNull("space_id") == id }
        if (own.isEmpty() && id != selectedSpaceId) continue
        entries += ScopeMenuEntry.SpaceRow(space)
        own.forEach { entries += ScopeMenuEntry.ProjectRow(it) }
    }
    val ungrouped = visible.filter { it.stringOrNull("space_id") !in spaceIds }
    if (ungrouped.isNotEmpty()) {
        entries += ScopeMenuEntry.GroupHeader("スペースなし")
        ungrouped.forEach { entries += ScopeMenuEntry.ProjectRow(it) }
    }
    return entries
}

@Composable
private fun ScopeDot(row: JSONObject?) {
    val tint = workspaceColor(row) ?: return
    Box(Modifier.size(11.dp).background(Color(tint), CircleShape)
        .border(1.dp, MaterialTheme.colorScheme.onSurface.copy(alpha = 0.35f), CircleShape))
    Spacer(Modifier.width(6.dp))
}

/** Screens that belong to a space and a project. They share one header at the very top. */
internal fun hasWorkspaceScope(route: String) = route.substringBefore('/') in
    setOf("chat", "work", "tasks", "calendar", "projects", "reports", "docs", "memory", "filer")

/** Moves the header to the project of an opened conversation, work or project. */
internal suspend fun MobileClient.followProject(id: String?) {
    if (id == null || projectId.value == id) return
    try {
        val row = get("/api/projects", cache = true).rows("projects").find { it.stringOrNull("id") == id } ?: return
        selectProject(id, row.stringOrNull("space_id"))
    } catch (e: CancellationException) {
        throw e
    } catch (_: Exception) {
        // Without the project list the header keeps what was selected.
    }
}

/** Rows of the space list: 全体 and the spaces. */
internal fun spaceMenuEntries(entries: List<ScopeMenuEntry>) =
    entries.filter { it is ScopeMenuEntry.All || it is ScopeMenuEntry.SpaceRow }

/** Rows of the project list: those of the chosen space, or every project under its space. */
internal fun projectMenuEntries(entries: List<ScopeMenuEntry>, spaceId: String?) =
    if (spaceId == null) entries else entries.filter {
        it is ScopeMenuEntry.All || it is ScopeMenuEntry.ProjectRow && it.row.stringOrNull("space_id") == spaceId
    }

@Composable
internal fun WorkspaceScopeBar(
    client: MobileClient, modifier: Modifier = Modifier, taskCounts: TaskCountRequest? = null,
    guard: (() -> Unit) -> Unit = { it() },
) {
    val project by client.projectId.collectAsStateWithLifecycle()
    val selectedSpace by client.spaceId.collectAsStateWithLifecycle()
    val revision by client.permissionRevision.collectAsStateWithLifecycle()
    val online by client.online.collectAsStateWithLifecycle()
    // "space", "project" or null
    var open by remember(client) { mutableStateOf<String?>(null) }
    val expanded = open != null
    var projects by remember(client, revision) { mutableStateOf(emptyList<JSONObject>()) }
    var spaces by remember(client, revision) { mutableStateOf(emptyList<JSONObject>()) }
    val action = rememberAction(client, revision)
    var counts by remember(client, revision, expanded, online, taskCounts) { mutableStateOf<TaskScopeCounts?>(null) }
    LaunchedEffect(client, revision, expanded, online, taskCounts) {
        if (!expanded || !online || taskCounts == null) return@LaunchedEffect
        try {
            val reply = client.get("/api/tasks", taskCounts.parameters(LocalDate.now()))
            if (!reply.offline && client.permissionRevision.value == revision) counts = TaskScopeCounts(reply.obj())
        } catch (e: CancellationException) {
            throw e
        } catch (_: Exception) {
            // Keep selection available without displaying stale or fabricated zeroes.
            counts = null
        }
    }
    LaunchedEffect(client, revision, online, expanded, project, selectedSpace) {
        if (!expanded && project == null && selectedSpace == null) return@LaunchedEffect
        action.run {
            projects = client.get("/api/projects", cache = true).obj().getJSONArray("projects").objects()
            spaces = client.get("/api/spaces", cache = true).obj().getJSONArray("spaces").objects()
        }
    }
    val projectRow = project?.let { id -> projects.find { it.stringOrNull("id") == id } }
    val space = selectedSpace ?: projectRow?.stringOrNull("space_id")
    val spaceRow = space?.let { id -> spaces.find { it.stringOrNull("id") == id } }
    val entries = remember(spaces, projects, project, space) { scopeMenuEntries(spaces, projects, project, space) }
    fun choose(id: String?, spaceId: String?) {
        open = null
        if (id == project && spaceId == selectedSpace) return
        guard { action.run { client.selectProject(id, spaceId) } }
    }
    val darkSurface = MaterialTheme.colorScheme.surface.luminance() < 0.5f
    fun menuItem(
        label: String,
        row: JSONObject?,
        indent: Boolean,
        selected: Boolean,
        count: Int?,
        onClick: () -> Unit,
    ): AoiMenuEntry {
        val textColor = scopeTextColor(row, darkSurface)?.let { Color(it) }
        val dotColor = parseScopeColor(row?.stringOrNull("color"))
        return AoiMenuEntry(
            label = label,
            selected = selected,
            enabled = !action.busy,
            leadingDotColor = dotColor,
            leadingDotSize = 8.dp,
            indentDp = if (indent) 14.dp else 0.dp,
            trailingText = count?.toString(),
            labelColorOverride = textColor,
            onClick = onClick,
        )
    }
    fun menuHeading(label: String, row: JSONObject? = null): AoiMenuEntry = AoiMenuEntry(
        label = label,
        leadingDotColor = parseScopeColor(row?.stringOrNull("color")),
        leadingDotSize = 8.dp,
        isSectionHeader = true,
    )
    @Composable
    fun picker(
        kind: String,
        title: String,
        value: String,
        row: JSONObject?,
        menuEntries: () -> List<AoiMenuEntry>,
        searchable: Boolean = false,
    ) = Box {
        TextButton({ open = kind }, Modifier.heightIn(min = 40.dp).semantics { contentDescription = "$title　$value" },
            shape = RoundedCornerShape(12.dp),
            colors = ButtonDefaults.textButtonColors(contentColor = MaterialTheme.colorScheme.onSurface),
            contentPadding = PaddingValues(horizontal = 8.dp)) {
            ScopeDot(row)
            Text(value, Modifier.weight(1f, fill = false), fontSize = 14.sp, fontWeight = FontWeight.SemiBold,
                maxLines = 1, overflow = TextOverflow.Ellipsis,
                color = scopeTextColor(row, darkSurface)?.let { Color(it) } ?: MaterialTheme.colorScheme.onSurface)
            Text(" ⌄", color = MaterialTheme.colorScheme.onSurfaceVariant)
        }
        AoiDropdownMenu(
            expanded = open == kind,
            onDismissRequest = { open = null },
            entries = emptyList(),
            entriesProvider = menuEntries,
            searchable = searchable,
            searchPlaceholder = "${title}を検索",
            minWidth = 220.dp,
            maxWidth = 300.dp,
            maxHeight = 440.dp,
            headerContent = if (action.busy || action.message != null) {
                {
                    if (action.busy) LinearProgressIndicator(Modifier.fillMaxWidth())
                    action.message?.let { Text(it, Modifier.padding(12.dp), color = MaterialTheme.colorScheme.error) }
                }
            } else null,
        )
    }
    Row(modifier.fillMaxWidth().background(MaterialTheme.colorScheme.surface).padding(horizontal = 4.dp),
        verticalAlignment = Alignment.CenterVertically) {
        Box(Modifier.weight(1f, fill = false)) {
            val spaceItems = {
                spaceMenuEntries(entries).map { entry ->
                    if (entry is ScopeMenuEntry.SpaceRow) {
                        val id = entry.row.stringOrNull("id")
                        menuItem(
                            entry.row.optString("name"),
                            entry.row,
                            indent = false,
                            selected = space == id,
                            count = id?.let { counts?.space(it) },
                        ) { choose(null, id) }
                    } else {
                        menuItem(
                            "すべてのスペース",
                            null,
                            indent = false,
                            selected = space == null,
                            count = counts?.total,
                        ) { choose(null, null) }
                    }
                }
            }
            picker(
                "space",
                "スペース",
                when {
                    space == null -> "すべてのスペース"
                    else -> spaceRow?.optString("name") ?: "選択中"
                },
                spaceRow,
                spaceItems,
            )
        }
        Text("/", color = MaterialTheme.colorScheme.onSurfaceVariant)
        Box(Modifier.weight(1f, fill = false)) {
            val projectItems = {
                projectMenuEntries(entries, space).map { entry ->
                    when (entry) {
                        ScopeMenuEntry.All -> menuItem(
                            "すべてのプロジェクト",
                            null,
                            indent = false,
                            selected = project == null,
                            count = if (space == null) counts?.total else counts?.space(space),
                        ) { choose(null, space) }
                        is ScopeMenuEntry.GroupHeader -> menuHeading(entry.label)
                        is ScopeMenuEntry.SpaceRow -> menuHeading(entry.row.optString("name"), entry.row)
                        is ScopeMenuEntry.ProjectRow -> {
                            val id = entry.row.stringOrNull("id")
                            menuItem(
                                entry.row.optString("name") + if (entry.row.opt("is_completed") == true) "（完了）" else "",
                                entry.row,
                                indent = space == null,
                                selected = project == id,
                                count = id?.let { counts?.project(it) },
                            ) { choose(id, entry.row.stringOrNull("space_id")) }
                        }
                    }
                }
            }
            picker(
                "project",
                "プロジェクト",
                when {
                    project == null -> "すべてのプロジェクト"
                    else -> projectRow?.optString("name") ?: "選択中"
                },
                projectRow,
                projectItems,
                searchable = true,
            )
        }
    }
}

@Composable
internal fun PrimaryBar(route: String, open: (String) -> Unit, showTopDivider: Boolean = true,
    asks: Int = 0, guest: Boolean = false) {
    val colors = MaterialTheme.colorScheme
    val aoi = MaterialTheme.aoiColors
    Column(Modifier.fillMaxWidth().background(colors.surface)) {
        if (showTopDivider) HorizontalDivider(color = colors.outlineVariant)
        Row(Modifier.fillMaxWidth().selectableGroup().heightIn(min = 52.dp)) {
            primaryTabs.forEach { (target, label) ->
                if (guest && target == "apps") return@forEach
                val current = workspaceTab(route) == target
                val color = if (current) aoi.navSelected else colors.onSurfaceVariant
                Column(
                    Modifier.weight(1f)
                        .selectable(selected = current, role = Role.Tab, onClick = { open(target) })
                        .heightIn(min = 48.dp).padding(vertical = 4.dp),
                    horizontalAlignment = Alignment.CenterHorizontally,
                ) {
                    Box(
                        Modifier
                            .background(
                                if (current) aoi.navIndicator else Color.Transparent,
                                RoundedCornerShape(12.dp),
                            )
                            .padding(horizontal = 9.dp, vertical = 2.dp),
                        contentAlignment = Alignment.Center,
                    ) {
                        CompositionLocalProvider(LocalContentColor provides color) {
                            if (target == "today" && asks > 0) {
                                BadgedBox(badge = {
                                    Badge(Modifier.semantics { contentDescription = "返事がいる $asks 件" }) {
                                        Text(if (asks > 99) "99+" else asks.toString())
                                    }
                                }) { Mark(target) }
                            } else Mark(target)
                        }
                    }
                    Text(
                        label,
                        fontSize = 11.sp,
                        lineHeight = 14.sp,
                        maxLines = 2,
                        fontWeight = if (current) FontWeight.SemiBold else FontWeight.Normal,
                        color = color,
                    )
                }
            }
        }
    }
}
