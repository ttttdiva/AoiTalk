package com.aoitalk.mobile.docs

import androidx.compose.foundation.Canvas
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.SpanStyle
import androidx.compose.ui.text.buildAnnotatedString
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import com.aoitalk.mobile.AoiDropdownMenu
import com.aoitalk.mobile.AoiMenuEntry
import com.aoitalk.mobile.Mark

internal enum class DocIcon { Clip, Add, Next, Down, Edit, Properties, Indent, Outdent }

@Composable
internal fun DocButton(label: String, icon: DocIcon, enabled: Boolean = true, click: () -> Unit) {
    IconButton(click, Modifier.semantics { contentDescription = label }, enabled = enabled) {
        DocMark(icon)
    }
}

@Composable
internal fun DocMark(icon: DocIcon, iconSize: Dp = 22.dp) {
    val color = LocalContentColor.current
    Canvas(Modifier.size(iconSize)) {
        val u = size.width / 24f
        val stroke = Stroke(1.8f * u, cap = StrokeCap.Round)
        fun point(x: Int, y: Int) = Offset(x * u, y * u)
        fun line(x: Int, y: Int, a: Int, b: Int) = drawLine(color, point(x, y), point(a, b), stroke.width, StrokeCap.Round)
        when (icon) {
            DocIcon.Clip -> {
                line(12, 3, 12, 14); line(7, 9, 12, 14); line(12, 14, 17, 9)
                line(3, 14, 3, 20); line(3, 20, 21, 20); line(21, 20, 21, 14)
            }
            DocIcon.Add -> { line(4, 12, 20, 12); line(12, 4, 12, 20) }
            DocIcon.Down -> { line(6, 9, 12, 15); line(12, 15, 18, 9) }
            DocIcon.Next -> { line(9, 6, 15, 12); line(15, 12, 9, 18) }
            DocIcon.Edit -> {
                line(4, 16, 17, 3); line(17, 3, 21, 7); line(21, 7, 8, 20)
                line(8, 20, 3, 21); line(3, 21, 4, 16); line(14, 6, 18, 10)
            }
            DocIcon.Properties -> {
                for (y in listOf(5, 12, 19)) line(3, y, 21, y)
                line(8, 3, 8, 7); line(16, 10, 16, 14); line(9, 17, 9, 21)
            }
            DocIcon.Indent -> {
                line(4, 5, 20, 5); line(11, 10, 20, 10); line(11, 14, 20, 14); line(4, 19, 20, 19)
                line(4, 9, 8, 12); line(8, 12, 4, 15)
            }
            DocIcon.Outdent -> {
                line(4, 5, 20, 5); line(11, 10, 20, 10); line(11, 14, 20, 14); line(4, 19, 20, 19)
                line(8, 9, 4, 12); line(4, 12, 8, 15)
            }
        }
    }
}

@Composable
internal fun DocMenu(label: String, icon: DocIcon, items: List<Pair<String, () -> Unit>>) {
    var open by remember { mutableStateOf(false) }
    Box {
        DocButton(label, icon) { open = true }
        AoiDropdownMenu(
            expanded = open,
            onDismissRequest = { open = false },
            entries = items.map { (text, pick) ->
                AoiMenuEntry(label = text, onClick = pick)
            },
        )
    }
}

// The page list is a directory. Verbatim blocks belong to the opened document.
internal fun DocsBranch.showsSource(child: Node) = parent != null && child.typed

// Transform only the reading surface. Editing and copying source still use the original string.
private val tokens = Regex("""\[\[(?:node|task|user|file):([^\]|\r\n]+)(?:\|([^\]\r\n]*))?]]|#[^\s#]+""")

internal fun docTitle(text: String, accent: SpanStyle, tag: SpanStyle) = buildAnnotatedString {
    var start = 0
    for (match in tokens.findAll(text)) {
        append(text.substring(start, match.range.first))
        val at = length
        val reference = match.value.startsWith("[[")
        append(if (reference) match.groupValues[2].ifBlank { match.groupValues[1] } else match.value)
        addStyle(if (reference) accent else tag, at, length)
        start = match.range.last + 1
    }
    append(text.substring(start))
}

@Composable
private fun styledTitle(title: String): androidx.compose.ui.text.AnnotatedString {
    val colors = MaterialTheme.colorScheme
    return remember(title, colors.primary, colors.tertiary) {
        docTitle(title, SpanStyle(color = colors.primary), SpanStyle(color = colors.tertiary))
    }
}

@Composable
internal fun PageRow(
    title: String, pageInfo: String, parentTitle: String? = null, hasChildren: Boolean = false, open: () -> Unit,
) {
    val colors = MaterialTheme.colorScheme
    Row(Modifier.fillMaxWidth().clickable(onClick = open).heightIn(min = 48.dp),
        verticalAlignment = Alignment.CenterVertically) {
        Box(Modifier.width(36.dp), contentAlignment = Alignment.CenterStart) {
            CompositionLocalProvider(LocalContentColor provides colors.primary) { Mark("docs") }
        }
        Column(Modifier.weight(1f).padding(vertical = 7.dp)) {
            Text(styledTitle(title), style = MaterialTheme.typography.bodyMedium,
                fontWeight = FontWeight.Normal, maxLines = 1, overflow = TextOverflow.Ellipsis)
            if (pageInfo.isNotBlank()) Text(pageInfo, color = colors.onSurfaceVariant,
                style = MaterialTheme.typography.bodySmall, maxLines = 1, overflow = TextOverflow.Ellipsis)
            if (!parentTitle.isNullOrEmpty()) Text(parentTitle, color = colors.onSurfaceVariant,
                style = MaterialTheme.typography.labelSmall, maxLines = 1, overflow = TextOverflow.Ellipsis)
        }
        if (hasChildren) {
            CompositionLocalProvider(LocalContentColor provides colors.onSurfaceVariant) { DocMark(DocIcon.Next) }
        }
    }
    HorizontalDivider(color = colors.outlineVariant)
}

internal data class OutlineMarkerSpec(
    val showToggle: Boolean,
    val toggleDescription: String?,
)

internal fun outlineMarkerSpec(hasChildren: Boolean, expanded: Boolean): OutlineMarkerSpec =
    OutlineMarkerSpec(
        showToggle = hasChildren,
        toggleDescription = if (hasChildren) (if (expanded) "折りたたむ" else "展開") else null,
    )

@Composable
internal fun DocRow(title: String, heading: Boolean, expanded: Boolean, toggle: (() -> Unit)?, open: () -> Unit,
                    inlineTitle: (@Composable (androidx.compose.ui.text.TextStyle) -> Unit)?) {
    val colors = MaterialTheme.colorScheme
    val markerSpec = outlineMarkerSpec(hasChildren = toggle != null, expanded = expanded)
    val style = if (heading) MaterialTheme.typography.titleMedium.copy(fontWeight = FontWeight.SemiBold)
        else MaterialTheme.typography.bodyMedium
    val tap = if (inlineTitle == null) Modifier.clickable(onClick = open).semantics {
        if (title.isEmpty()) contentDescription = "空行を開く"
    } else Modifier
    Row(Modifier.fillMaxWidth()) {
        val toggleSlot = Modifier.width(24.dp).height(28.dp)
        if (toggle == null) {
            Spacer(toggleSlot)
        } else {
            Box(toggleSlot.clickable(role = Role.Button, onClick = toggle)
                .semantics { contentDescription = markerSpec.toggleDescription ?: "" },
                contentAlignment = Alignment.Center) {
                CompositionLocalProvider(LocalContentColor provides colors.onSurfaceVariant) {
                    DocMark(if (expanded) DocIcon.Down else DocIcon.Next, iconSize = 18.dp)
                }
            }
        }
        Column(Modifier.weight(1f).then(tap).padding(start = 2.dp, top = 4.dp, bottom = 4.dp)) {
            if (inlineTitle != null) inlineTitle(style) else Text(styledTitle(title), style = style)
        }
    }
}
