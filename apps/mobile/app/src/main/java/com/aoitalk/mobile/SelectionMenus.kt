package com.aoitalk.mobile

import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.ReadOnlyComposable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.SolidColor
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import org.json.JSONObject

/**
 * Semantic status color shared between task list indicators, task details, and status dropdowns.
 */
@Composable
@ReadOnlyComposable
internal fun taskStatusColor(status: String): Color {
    val colors = MaterialTheme.colorScheme
    val aoi = MaterialTheme.aoiColors
    return when (status) {
        "cancelled" -> colors.outline
        "closed", "done", "completed" -> aoi.success
        "in_progress" -> colors.primary
        "on_hold" -> colors.tertiary
        "blocked" -> aoi.warning
        else -> colors.onSurfaceVariant
    }
}

internal fun parseScopeColor(raw: String?): Color? {
    val hex = raw?.trim()?.removePrefix("#")?.takeIf { it.isNotEmpty() } ?: return null
    val argb = when (hex.length) {
        6 -> hex.toLongOrNull(16)?.let { 0xFF000000L or it }
        8 -> hex.toLongOrNull(16)
        else -> null
    } ?: return null
    return Color(argb.toInt())
}

internal data class AoiMenuEntry(
    val label: String,
    val selected: Boolean = false,
    val enabled: Boolean = true,
    val leadingDotColor: Color? = null,
    val leadingDotSize: Dp = 9.dp,
    val indentDp: Dp = 0.dp,
    val trailingText: String? = null,
    val labelColorOverride: Color? = null,
    val destructive: Boolean = false,
    val isSectionHeader: Boolean = false,
    val dividerBefore: Boolean = false,
    val onClick: () -> Unit = {},
)

/**
 * Unified dropdown menu used across selection controls (status, priority, project/space scope,
 * sort, filter, etc.). Provides consistent surface/border elevation, 44dp+ touch targets,
 * leading color dots, hierarchical indentation, ellipsis truncation, optional inline search,
 * and selected checkmark styling in both dark and light themes.
 */
@Composable
internal fun AoiDropdownMenu(
    expanded: Boolean,
    onDismissRequest: () -> Unit,
    entries: List<AoiMenuEntry>,
    modifier: Modifier = Modifier,
    searchable: Boolean = false,
    searchPlaceholder: String = "絞り込み",
    emptyText: String = "該当なし",
    minWidth: Dp = 184.dp,
    maxWidth: Dp = 300.dp,
    maxHeight: Dp = 440.dp,
    entriesProvider: (() -> List<AoiMenuEntry>)? = null,
    headerContent: (@Composable () -> Unit)? = null,
) {
    val colors = MaterialTheme.colorScheme
    var query by remember(expanded) { mutableStateOf("") }

    DropdownMenu(
        expanded = expanded,
        onDismissRequest = onDismissRequest,
        modifier = modifier.widthIn(min = minWidth, max = maxWidth).heightIn(max = maxHeight),
        shape = RoundedCornerShape(14.dp),
        containerColor = colors.surface,
        border = BorderStroke(1.dp, colors.outlineVariant),
    ) {
        // Build scope entries only while this popup content is composed, including its exit transition.
        val popupEntries = entriesProvider?.invoke() ?: entries
        val showSearch = searchable && popupEntries.count { !it.isSectionHeader } >= 6
        val trimmedQuery = query.trim()
        val filteredEntries = remember(popupEntries, trimmedQuery, showSearch) {
            if (!showSearch || trimmedQuery.isEmpty()) {
                popupEntries
            } else {
                popupEntries.filter { entry ->
                    !entry.isSectionHeader && entry.label.contains(trimmedQuery, ignoreCase = true)
                }
            }
        }
        headerContent?.invoke()
        if (showSearch) {
            Box(
                Modifier
                    .fillMaxWidth()
                    .padding(horizontal = 10.dp, vertical = 6.dp)
                    .background(colors.surfaceContainerHigh, RoundedCornerShape(8.dp))
                    .border(1.dp, colors.outlineVariant, RoundedCornerShape(8.dp))
                    .padding(horizontal = 10.dp, vertical = 7.dp),
                contentAlignment = Alignment.CenterStart,
            ) {
                BasicTextField(
                    value = query,
                    onValueChange = { query = it },
                    singleLine = true,
                    textStyle = MaterialTheme.typography.bodySmall.copy(color = colors.onSurface),
                    cursorBrush = SolidColor(colors.primary),
                    modifier = Modifier
                        .fillMaxWidth()
                        .semantics { contentDescription = searchPlaceholder },
                    decorationBox = { inner ->
                        if (query.isEmpty()) {
                            Text(
                                searchPlaceholder,
                                style = MaterialTheme.typography.bodySmall,
                                color = colors.onSurfaceVariant,
                                maxLines = 1,
                                overflow = TextOverflow.Ellipsis,
                            )
                        }
                        inner()
                    },
                )
            }
            HorizontalDivider(color = colors.outlineVariant.copy(alpha = 0.6f))
        }

        if (filteredEntries.isEmpty()) {
            Text(
                emptyText,
                modifier = Modifier.padding(horizontal = 14.dp, vertical = 10.dp),
                style = MaterialTheme.typography.bodySmall,
                color = colors.onSurfaceVariant,
            )
            return@DropdownMenu
        }

        filteredEntries.forEachIndexed { index, entry ->
            if (entry.dividerBefore && index > 0) {
                HorizontalDivider(
                    modifier = Modifier.padding(vertical = 2.dp),
                    color = colors.outlineVariant.copy(alpha = 0.6f),
                )
            }
            if (entry.isSectionHeader) {
                Row(
                    modifier = Modifier
                        .fillMaxWidth()
                        .padding(
                            start = 12.dp + entry.indentDp,
                            end = 12.dp,
                            top = if (index == 0) 4.dp else 8.dp,
                            bottom = 3.dp,
                        ),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(7.dp),
                ) {
                    if (entry.leadingDotColor != null) {
                        Box(
                            Modifier
                                .size(entry.leadingDotSize)
                                .clip(CircleShape)
                                .background(entry.leadingDotColor),
                        )
                    }
                    Text(
                        entry.label,
                        style = MaterialTheme.typography.labelSmall,
                        fontWeight = FontWeight.SemiBold,
                        color = colors.onSurfaceVariant,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                    )
                }
                return@forEachIndexed
            }

            val labelColor = when {
                !entry.enabled -> colors.onSurface.copy(alpha = 0.38f)
                entry.destructive -> colors.error
                entry.labelColorOverride != null -> entry.labelColorOverride
                entry.selected -> colors.onSecondaryContainer
                else -> colors.onSurface
            }

            DropdownMenuItem(
                modifier = Modifier
                    .heightIn(min = 44.dp)
                    .background(
                        if (entry.selected) colors.secondaryContainer.copy(alpha = 0.55f)
                        else Color.Transparent,
                    ),
                contentPadding = PaddingValues(
                    start = 12.dp + entry.indentDp,
                    end = 12.dp,
                    top = 6.dp,
                    bottom = 6.dp,
                ),
                enabled = entry.enabled,
                text = {
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(9.dp),
                    ) {
                        if (entry.leadingDotColor != null) {
                            Box(
                                Modifier
                                    .size(entry.leadingDotSize)
                                    .clip(CircleShape)
                                    .background(
                                        if (entry.enabled) entry.leadingDotColor
                                        else entry.leadingDotColor.copy(alpha = 0.38f),
                                    ),
                            )
                        }
                        Text(
                            entry.label,
                            modifier = Modifier.weight(1f),
                            color = labelColor,
                            style = MaterialTheme.typography.bodyMedium,
                            fontWeight = if (entry.selected) FontWeight.SemiBold else FontWeight.Normal,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                        )
                        when {
                            entry.selected -> {
                                Spacer(Modifier.width(4.dp))
                                Text(
                                    "✓",
                                    color = colors.primary,
                                    style = MaterialTheme.typography.labelLarge,
                                    fontWeight = FontWeight.Bold,
                                )
                            }
                            !entry.trailingText.isNullOrBlank() -> {
                                Spacer(Modifier.width(4.dp))
                                Text(
                                    entry.trailingText,
                                    color = colors.onSurfaceVariant,
                                    style = MaterialTheme.typography.labelSmall,
                                    maxLines = 1,
                                )
                            }
                        }
                    }
                },
                onClick = {
                    onDismissRequest()
                    entry.onClick()
                },
            )
        }
    }
}

/**
 * Builds status selection menu entries with unified task status colors and checkmarks.
 */
@Composable
internal fun taskStatusMenuEntries(
    currentStatus: String,
    enabled: Boolean = true,
    includeAllOption: Boolean = false,
    allLabel: String = "すべて",
    onSelect: (String) -> Unit,
): List<AoiMenuEntry> {
    val result = mutableListOf<AoiMenuEntry>()
    if (includeAllOption) {
        result += AoiMenuEntry(
            label = allLabel,
            selected = currentStatus.isEmpty(),
            enabled = enabled,
            onClick = { onSelect("") },
        )
    }
    for ((key, name) in taskStates) {
        val selected = currentStatus == key || (currentStatus == "todo" && key == "open")
        result += AoiMenuEntry(
            label = name,
            selected = selected,
            enabled = enabled,
            leadingDotColor = taskStatusColor(key),
            leadingDotSize = 10.dp,
            onClick = { if (!selected) onSelect(key) },
        )
    }
    return result
}

/**
 * Builds hierarchical Space -> Project selection menu entries with Space/Project colors
 * and indentation, suitable for task creation/editing and other project pickers.
 */
internal fun hierarchicalProjectMenuEntries(
    spaces: List<JSONObject>,
    projects: List<JSONObject>,
    selectedProjectId: String?,
    defaultColor: Color,
    allowUnassigned: Boolean = false,
    unassignedLabel: String = "未指定",
    enabled: Boolean = true,
    onSelect: (String?) -> Unit,
): List<AoiMenuEntry> {
    val entries = mutableListOf<AoiMenuEntry>()
    if (allowUnassigned) {
        entries += AoiMenuEntry(
            label = unassignedLabel,
            selected = selectedProjectId.isNullOrBlank(),
            enabled = enabled,
            onClick = { onSelect(null) },
        )
    }

    val projectsBySpace = LinkedHashMap<String, MutableList<JSONObject>>()
    val orphanProjects = mutableListOf<JSONObject>()
    val spaceIds = spaces.mapNotNull { it.stringOrNull("id") }.toSet()
    for (project in projects) {
        val sid = project.stringOrNull("space_id")
        if (sid != null && sid in spaceIds) {
            projectsBySpace.getOrPut(sid) { mutableListOf() }.add(project)
        } else {
            orphanProjects.add(project)
        }
    }

    for (space in spaces) {
        val sid = space.stringOrNull("id") ?: continue
        val childProjects = projectsBySpace[sid].orEmpty()
        if (childProjects.isEmpty()) continue
        val spaceColor = parseScopeColor(space.stringOrNull("color")) ?: defaultColor
        entries += AoiMenuEntry(
            label = space.label("name"),
            leadingDotColor = spaceColor,
            leadingDotSize = 8.dp,
            isSectionHeader = true,
            dividerBefore = entries.isNotEmpty(),
        )
        for (project in childProjects) {
            val pid = project.stringOrNull("id") ?: continue
            val projectColor = parseScopeColor(project.stringOrNull("color")) ?: spaceColor
            entries += AoiMenuEntry(
                label = project.label("name"),
                selected = selectedProjectId == pid,
                enabled = enabled,
                leadingDotColor = projectColor,
                leadingDotSize = 8.dp,
                indentDp = 12.dp,
                onClick = { onSelect(pid) },
            )
        }
    }

    for (project in orphanProjects) {
        val pid = project.stringOrNull("id") ?: continue
        val projectColor = parseScopeColor(project.stringOrNull("color")) ?: defaultColor
        entries += AoiMenuEntry(
            label = project.label("name"),
            selected = selectedProjectId == pid,
            enabled = enabled,
            leadingDotColor = projectColor,
            leadingDotSize = 8.dp,
            onClick = { onSelect(pid) },
        )
    }

    return entries
}
