package com.aoitalk.mobile.chat

import android.content.SharedPreferences
import androidx.compose.foundation.layout.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import org.json.JSONObject
import kotlin.math.roundToInt

internal data class MotionTuning(val softness: Int = 100, val amplitude: Int = 100, val damping: Int = 100)

private val regions = mapOf(
    "s0" to "臀部（自動）", "s4" to "臀部（手動）", "s1" to "大腿部",
    "s2" to "骨盤下部（正中）", "s3" to "胸部（手動）",
)

private fun tuningFrom(saved: JSONObject? = null) = regions.keys.associateWith { id ->
    val values = saved?.optJSONObject(id)
    fun percent(key: String, default: Int, min: Int = 65) =
        (values?.opt(key) as? Number)?.toDouble()?.takeIf { it.isFinite() }
            ?.roundToInt()?.coerceIn(min, 145) ?: default
    MotionTuning(
        softness = percent("softness", if (id == "s4") 80 else 100),
        amplitude = percent("amplitude", when (id) { "s3" -> 25; "s4" -> 40; else -> 100 }, 0),
        damping = percent("damping", 100),
    )
}

/** Shape uses 0..1. The five motion groups use integer percentages, including values above 100. */
internal data class R18State(
    val enabled: Boolean = false,
    val style: String = "dress",
    val bare: Boolean = false,
    val opening: Float = 0f,
    val depth: Float = 0f,
    val rear: Float = 0f,
    val tuning: Map<String, MotionTuning> = tuningFrom(),
    val linked: Boolean = false,
    val depthDrag: Boolean = false,
    val study: Boolean = false,
    val resetSerial: Int = 0,
) {
    private fun tuningJson() = JSONObject().apply {
        tuning.forEach { (id, values) ->
            put(id, JSONObject().put("softness", values.softness)
                .put("amplitude", values.amplitude).put("damping", values.damping))
        }
    }

    fun json(): JSONObject = JSONObject()
        .put("enabled", enabled).put("style", style).put("bare", bare)
        .put("opening", opening.toDouble()).put("depth", depth.toDouble()).put("rear", rear.toDouble())
        .put("tuning", tuningJson()).put("linked", linked).put("depthDrag", depthDrag)
        .put("study", enabled && study).put("resetSerial", resetSerial)

    fun save(prefs: SharedPreferences) {
        prefs.edit().putBoolean("r18", enabled).putString("r18-style", style)
            .putBoolean("r18-bare", bare).putFloat("r18-opening", opening)
            .putFloat("r18-depth", depth).putFloat("r18-rear", rear)
            .putString("r18-tuning", tuningJson().toString())
            .putBoolean("r18-linked", linked).putBoolean("r18-depth-drag", depthDrag).apply()
    }

    companion object {
        fun load(prefs: SharedPreferences): R18State {
            fun shape(key: String) = prefs.getFloat(key, 0f).takeIf { it.isFinite() }?.coerceIn(0f, 1f) ?: 0f
            val saved = prefs.getString("r18-tuning", null)?.let { runCatching { JSONObject(it) }.getOrNull() }
            return R18State(
                enabled = prefs.getBoolean("r18", false),
                style = prefs.getString("r18-style", "dress")?.takeIf { it in listOf("dress", "pattern", "body") } ?: "dress",
                bare = prefs.getBoolean("r18-bare", false),
                opening = shape("r18-opening"), depth = shape("r18-depth"), rear = shape("r18-rear"),
                tuning = tuningFrom(saved),
                linked = prefs.getBoolean("r18-linked", false),
                depthDrag = prefs.getBoolean("r18-depth-drag", false),
            )
        }
    }
}

/** The R-18 switch in the room's … menu. Tapping it keeps the menu open. */
@Composable
internal fun R18MenuRow(enabled: Boolean, toggle: (Boolean) -> Unit) {
    DropdownMenuItem(
        text = { Text("R-18") },
        trailingIcon = { Switch(checked = enabled, onCheckedChange = toggle) },
        onClick = { toggle(!enabled) },
    )
}

@Composable
internal fun R18StorageButton(state: R18State, change: (R18State) -> Unit, modifier: Modifier = Modifier) {
    var open by remember { mutableStateOf(false) }
    var region by remember { mutableStateOf("s2") }
    Box(modifier) {
        FilledTonalIconButton(
            onClick = { open = true },
            modifier = Modifier.size(44.dp).semantics { contentDescription = "格納" },
        ) { ChatGlyph("body") }
        DropdownMenu(expanded = open, onDismissRequest = { open = false }) {
            Column(Modifier.width(284.dp).padding(horizontal = 14.dp, vertical = 6.dp)) {
                Text("character-01", style = MaterialTheme.typography.titleSmall)
                Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    listOf("dress" to "衣装", "pattern" to "インナー", "body" to "素体").forEach { (id, label) ->
                        FilterChip(state.style == id, { change(state.copy(style = id)) }, { Text(label) })
                    }
                }
                R18Switch("素足", state.bare) { change(state.copy(bare = it)) }
                R18Slider("開度", state.opening) { change(state.copy(opening = it)) }
                R18Slider("深度比", state.depth, enabled = state.opening > 0f) { change(state.copy(depth = it)) }
                R18Slider("後方補正", state.rear) { change(state.copy(rear = it)) }
                HorizontalDivider()
                R18Switch("動作比較", state.study) { change(state.copy(study = it)) }
                R18Switch("左右連動", state.linked) { change(state.copy(linked = it)) }
                R18Switch("上下ドラッグで奥行き調整", state.depthDrag) { change(state.copy(depthDrag = it)) }
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Text("調整部位", Modifier.weight(1f), style = MaterialTheme.typography.titleSmall)
                    HeaderSelect(region, regions, "調整部位") { region = it }
                }
                val values = state.tuning.getValue(region)
                fun update(next: MotionTuning) = change(state.copy(tuning = state.tuning + (region to next)))
                R18Slider("柔らかさ", values.softness.toFloat(), 65f..145f) { update(values.copy(softness = it.roundToInt())) }
                R18Slider("振幅", values.amplitude.toFloat(), 0f..145f) { update(values.copy(amplitude = it.roundToInt())) }
                R18Slider("減衰", values.damping.toFloat(), 65f..145f) { update(values.copy(damping = it.roundToInt())) }
                TextButton(onClick = {
                    change(state.copy(tuning = tuningFrom(), linked = false, depthDrag = false, resetSerial = state.resetSerial + 1))
                }) { Text("全ての部位の調整をリセット") }
            }
        }
    }
}

@Composable
private fun R18Switch(label: String, checked: Boolean, change: (Boolean) -> Unit) {
    Row(verticalAlignment = Alignment.CenterVertically) {
        Text(label, Modifier.weight(1f), style = MaterialTheme.typography.bodyMedium)
        Switch(checked, change, Modifier.semantics { contentDescription = label })
    }
}

@Composable
private fun R18Slider(
    label: String, value: Float, range: ClosedFloatingPointRange<Float> = 0f..1f,
    enabled: Boolean = true, change: (Float) -> Unit,
) {
    Row(verticalAlignment = Alignment.CenterVertically) {
        Text(label, Modifier.width(60.dp), style = MaterialTheme.typography.bodyMedium)
        Slider(value, change, Modifier.weight(1f).semantics { contentDescription = label },
            enabled = enabled, valueRange = range)
        val percent = if (range.endInclusive == 1f) value * 100 else value
        Text("${percent.roundToInt()}%", Modifier.width(40.dp), style = MaterialTheme.typography.labelMedium)
    }
}
