package com.aoitalk.mobile.chat

import androidx.compose.foundation.layout.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import com.aoitalk.mobile.ProtocolError
import org.json.JSONObject
import java.math.BigDecimal
import kotlin.math.round

private fun JSONObject.setting(path: String): Any = getJSONObject(path.substringBefore('.')).get(path.substringAfter('.'))
private fun JSONObject.setSetting(path: String, value: Any) {
    val group = path.substringBefore('.')
    if (!has(group)) put(group, JSONObject())
    getJSONObject(group).put(path.substringAfter('.'), value)
}
private fun sameValue(a: Any, b: Any) =
    if (a is Number && b is Number) a.toDouble() == b.toDouble() else a == b

internal data class PlaybackControl(val group: String, val groupLabel: String, val source: JSONObject) {
    val path = group + "." + source.requiredStr("id")
    val label = source.requiredStr("label")
    val kind = source.requiredStr("type")
    fun read(values: JSONObject): Any = values.setting(path)
    fun enabled(values: JSONObject): Boolean {
        val rules = source.optJSONObject("enabledWhen") ?: return true
        return rules.keys().asSequence().all { sameValue(values.setting(it), rules.get(it)) }
    }
    fun check(value: Any): Boolean = when (kind) {
        "boolean" -> value is Boolean
        "enum" -> value is String && source.children("options").any { it.opt("value") == value }
        "number" -> value is Number && value.toDouble() in source.getDouble("min")..source.getDouble("max")
        else -> false
    }
    fun snapped(value: Float): Double {
        val min = source.getDouble("min")
        val max = source.getDouble("max")
        val step = source.getDouble("step")
        val n = round((value.toDouble() - min) / step)
        return (BigDecimal.valueOf(min) + BigDecimal.valueOf(step) * BigDecimal.valueOf(n)).toDouble().coerceIn(min, max)
    }
}

/** The bundled runtime, not an Android field list, owns supported paths and all limits. */
internal class PlaybackSchema(data: JSONObject) {
    val version = data.getInt("version")
    private val groups = data.objList("groups")
    private val rules = data.objList("constraints")
    val fields = groups.flatMap { group ->
        group.objList("fields").map { PlaybackControl(group.requiredStr("id"), group.requiredStr("label"), it) }
    }

    init {
        require(version == 1 && fields.map { it.path }.distinct().size == fields.size)
    }

    fun controls(caps: JSONObject): List<PlaybackControl> {
        if (caps.opt("coreRef") != "canonical") return emptyList()
        if (caps.has("playbackSettings")) {
            val paths = caps.strings("playbackSettings").toSet()
            return fields.filter { it.path in paths }
        }
        val parameters = caps.strings("parameters").toSet()
        return fields.filter { field -> field.source.strings("parameters").any { it in parameters } }
    }

    fun verify(values: JSONObject) {
        if (values.opt("version") != version || fields.any { !it.check(it.read(values)) }) throw ProtocolError()
        for (rule in rules) {
            if (!applies(rule, values)) continue
            val (low, high) = rule.strings("paths")
            if ((values.setting(low) as Number).toDouble() > (values.setting(high) as Number).toDouble()) throw ProtocolError()
        }
    }

    private fun applies(rule: JSONObject, values: JSONObject): Boolean {
        if (rule.opt("kind") != "ordered") throw ProtocolError()
        val condition = rule.optJSONObject("when") ?: return true
        return condition.keys().asSequence().all { sameValue(values.setting(it), condition.get(it)) }
    }

    fun update(values: JSONObject, field: PlaybackControl, value: Any): JSONObject {
        require(field in fields && field.check(value) && field.enabled(values))
        val next = JSONObject(values.toString())
        next.setSetting(field.path, value)
        for (rule in rules) {
            if (!applies(rule, next)) continue
            val (low, high) = rule.strings("paths")
            if ((next.setting(low) as Number).toDouble() > (next.setting(high) as Number).toDouble()) {
                if (field.path == high) next.setSetting(low, next.setting(high))
                else next.setSetting(high, next.setting(low))
            }
        }
        verify(next)
        return next
    }

    fun patch(base: JSONObject, values: JSONObject, supported: List<PlaybackControl>): JSONObject {
        verify(values)
        val result = JSONObject().put("version", version)
        for (field in fields) {
            if (sameValue(field.read(base), field.read(values))) continue
            if (field !in supported) throw DeliveryError("この版では変更できない項目があります。設定を再取得してください。")
            result.setSetting(field.path, field.read(values))
        }
        return result
    }
}

@Composable
internal fun PlaybackEditor(
    fields: List<PlaybackControl>, settings: JSONObject, enabled: Boolean, edit: (PlaybackControl, Any) -> Unit,
) {
    val groups = fields.groupBy { it.groupLabel }
    var expanded by remember { mutableStateOf<String?>(null) }
    if (groups.isEmpty()) {
        Note("調整項目なし")
        return
    }
    HorizontalChoices {
        groups.forEach { (name, _) ->
            FilterChip(expanded == name, { expanded = if (expanded == name) null else name }, label = { Text(name) })
        }
    }
    for (field in groups[expanded].orEmpty()) {
        val value = field.read(settings)
        val available = enabled && field.enabled(settings)
        val label = field.label
        when (field.kind) {
            "boolean" -> PreferenceSwitch(label, value as Boolean, available) {
                edit(field, it)
            }
            "enum" -> {
                Text(label)
                HorizontalChoices {
                    for (option in field.source.objList("options")) {
                        val key = option.requiredStr("value")
                        FilterChip(value == key, { edit(field, key) }, enabled = available,
                            label = { Text(option.requiredStr("label")) })
                    }
                }
            }
            "number" -> {
                val number = (value as Number).toDouble()
                Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                    Text(label, Modifier.weight(1f))
                    Note(number.toBigDecimal().stripTrailingZeros().toPlainString() + field.source.textValue("unit"))
                }
                val min = field.source.getDouble("min")
                val max = field.source.getDouble("max")
                val step = field.source.getDouble("step")
                Row(verticalAlignment = Alignment.CenterVertically) {
                    TextButton({ edit(field, field.snapped((number - step).toFloat())) },
                        enabled = available && number > min, modifier = Modifier.width(48.dp)) { Text("−") }
                    Slider(number.toFloat(), { edit(field, field.snapped(it)) },
                        modifier = Modifier.weight(1f), enabled = available, valueRange = min.toFloat()..max.toFloat())
                    TextButton({ edit(field, field.snapped((number + step).toFloat())) },
                        enabled = available && number < max, modifier = Modifier.width(48.dp)) { Text("＋") }
                }
            }
        }
    }
}
