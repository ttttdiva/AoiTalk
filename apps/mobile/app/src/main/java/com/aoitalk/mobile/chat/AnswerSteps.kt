package com.aoitalk.mobile.chat

import android.content.Context
import androidx.compose.animation.core.LinearEasing
import androidx.compose.animation.core.RepeatMode
import androidx.compose.animation.core.animateFloat
import androidx.compose.animation.core.infiniteRepeatable
import androidx.compose.animation.core.rememberInfiniteTransition
import androidx.compose.animation.core.tween
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableLongStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.alpha
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import kotlinx.coroutines.delay
import org.json.JSONArray
import org.json.JSONObject
import java.io.InputStreamReader
import java.net.URL
import java.time.Instant

/**
 * Kotlin port of Web's apps/web/src/features/chat/steps.ts.
 * Loads the shared steps.json table from assets/chat/steps.json staged by Gradle.
 */
internal object StepTools {
    @Volatile private var loaded = false
    private var tools: Map<String, Pair<String, String>> = emptyMap()
    private var prefixes: List<Triple<String, String, String>> = emptyList()
    private var hidden: Set<String> = emptySet()
    private var targets: List<String> = emptyList()

    fun load(context: Context) {
        if (loaded) return
        synchronized(this) {
            if (loaded) return
            val json = try {
                context.assets.open("chat/steps.json").use { input ->
                    InputStreamReader(input, Charsets.UTF_8).readText()
                }
            } catch (_: Exception) {
                return
            }
            loadFromJson(json)
        }
    }

    internal fun loadFromJson(json: String) {
        val obj = JSONObject(json)
        tools = obj.optJSONObject("tools")?.let { toolsObj ->
            buildMap {
                val keys = toolsObj.keys()
                while (keys.hasNext()) {
                    val key = keys.next()
                    val arr = toolsObj.optJSONArray(key) ?: continue
                    if (arr.length() >= 2) put(key, arr.getString(0) to arr.getString(1))
                }
            }
        } ?: emptyMap()
        prefixes = obj.optJSONArray("prefixes")?.let { arr ->
            buildList {
                for (i in 0 until arr.length()) {
                    val p = arr.optJSONArray(i) ?: continue
                    if (p.length() >= 3) add(Triple(p.getString(0), p.getString(1), p.getString(2)))
                }
            }
        } ?: emptyList()
        hidden = obj.optJSONArray("hidden")?.let { arr ->
            buildSet {
                for (i in 0 until arr.length()) add(arr.getString(i))
            }
        } ?: emptySet()
        targets = obj.optJSONArray("targets")?.let { arr ->
            buildList {
                for (i in 0 until arr.length()) add(arr.getString(i))
            }
        } ?: emptyList()
        loaded = true
    }

    fun plainName(tool: String): String =
        tool.replace(Regex("^mcp__.+?__"), "")
            .replace(Regex("^.*[./]"), "")
            .replace(Regex("([a-z\\d])([A-Z])"), "$1_$2")
            .replace("-", "_")
            .lowercase()

    fun isHidden(tool: String): Boolean = plainName(tool) in hidden

    fun toolName(tool: String): Pair<String, String> {
        val name = plainName(tool)
        tools[name]?.let { return it }
        prefixes.firstOrNull { name.startsWith(it.first) }?.let { return it.second to it.third }
        return "apps" to tool
    }

    fun stepTarget(value: Any?): String {
        val fields: JSONObject = when (value) {
            is JSONObject -> value
            is String -> try { JSONObject(value) } catch (_: Exception) { return "" }
            else -> return ""
        }
        val key = targets.firstOrNull { name ->
            val raw = fields.opt(name)
            raw is String && raw.trim().isNotEmpty()
        } ?: return ""
        val raw = fields.optString(key).trim()
        if (raw.startsWith("http:", ignoreCase = true) || raw.startsWith("https:", ignoreCase = true)) {
            return try {
                URL(raw).host.removePrefix("www.")
            } catch (_: Exception) {
                raw
            }
        }
        if (Regex("path|^src$").containsMatchIn(key)) {
            return raw.split(Regex("[\\\\/]")).lastOrNull { it.isNotEmpty() } ?: raw
        }
        val line = raw.replace(Regex("\\s+"), " ")
        return if (line.length > 80) line.take(80) + "…" else line
    }
}

private const val STEP_LIMIT = 100
private val readableJapanese = Regex("[\\u3040-\\u30ff\\u4e00-\\u9fff]")

internal enum class StepState { RUNNING, DONE, FAILED }

internal enum class Phase(val label: String) {
    QUEUED("順番を待っています"),
    LOADING_MODEL("モデルを読み込んでいます"),
    READING("文章を読み込んでいます"),
    THINKING("考えています"),
    WRITING("書いています");

    companion object {
        fun parse(value: String?): Phase? = when (value?.trim()?.lowercase()) {
            "queued" -> QUEUED
            "loading_model" -> LOADING_MODEL
            "reading" -> READING
            "thinking" -> THINKING
            "writing" -> WRITING
            else -> null
        }
    }
}

internal data class Step(
    val id: String,
    val tool: String,
    val target: String,
    val started: Long,
    val ended: Long? = null,
    val ok: Boolean? = null,
    val count: Int? = null,
)

internal data class StepLine(
    val id: String,
    val icon: String,
    val label: String,
    val target: String,
    val times: Int,
    val count: Int?,
    val state: StepState,
    val started: Long,
    val ended: Long?,
)

private fun parseEpochMs(value: Any?, fallback: Long): Long {
    val text = value as? String ?: return fallback
    return try {
        Instant.parse(text).toEpochMilli()
    } catch (_: Exception) {
        timeOf(text)?.toEpochMilli() ?: fallback
    }
}

internal fun stepsFrom(records: JSONArray?, now: Long): List<Step> {
    if (records == null) return emptyList()
    val result = mutableListOf<Step>()
    for (i in 0 until records.length()) {
        val row = records.optJSONObject(i) ?: continue
        val tool = row.optString("tool").takeIf { it.isNotBlank() } ?: continue
        if (StepTools.isHidden(tool)) continue
        val id = row.optString("id").takeIf { it.isNotBlank() } ?: i.toString()
        val target = StepTools.stepTarget(row.opt("args"))
        val started = parseEpochMs(row.opt("started_at"), now)
        val endedRaw = row.opt("ended_at")
        val ended = if (endedRaw is String && endedRaw.isNotBlank()) parseEpochMs(endedRaw, now) else null
        val ok = if (row.has("ok") && !row.isNull("ok")) row.optBoolean("ok") else null
        val count = if (row.has("count") && !row.isNull("count")) row.optInt("count") else null
        result += Step(id, tool, target, started, ended, ok, count)
    }
    return result.takeLast(STEP_LIMIT)
}

internal fun applyStep(steps: List<Step>, event: JSONObject, now: Long): List<Step> {
    val type = event.optString("type")
    val data = event.optJSONObject("data") ?: event
    val tool = data.optString("tool").takeIf { it.isNotBlank() }
        ?: data.optString("tool_name").takeIf { it.isNotBlank() }
        ?: event.optString("tool").takeIf { it.isNotBlank() }
        ?: event.optString("tool_name").takeIf { it.isNotBlank() }
        ?: return steps
    if (StepTools.isHidden(tool)) return steps
    val id = data.optString("operation_id").takeIf { it.isNotBlank() }
        ?: data.optString("tool_call_id").takeIf { it.isNotBlank() }
        ?: event.optString("operation_id").takeIf { it.isNotBlank() }
        ?: event.optString("tool_call_id").takeIf { it.isNotBlank() }
        ?: ""
    val at = steps.indexOfLast { step -> if (id.isNotEmpty()) step.id == id else step.tool == tool && step.ended == null }
    val old = if (at >= 0) steps[at] else null
    val args = data.opt("tool_args") ?: data.opt("args") ?: event.opt("tool_args") ?: event.opt("args")
    if (type == "tool_start") {
        if (id.isNotEmpty() && old != null) return steps
        val created = Step(
            id = id.ifEmpty { "$tool:${steps.size}" },
            tool = tool,
            target = StepTools.stepTarget(args),
            started = parseEpochMs(data.opt("started_at") ?: event.opt("started_at"), now),
        )
        return (steps + created).takeLast(STEP_LIMIT)
    }
    val durationMs = when {
        data.has("duration_ms") && !data.isNull("duration_ms") -> data.optLong("duration_ms")
        event.has("duration_ms") && !event.isNull("duration_ms") -> event.optLong("duration_ms")
        else -> 0L
    }
    val ended = parseEpochMs(data.opt("ended_at") ?: event.opt("ended_at"), now)
    val ok = when {
        data.has("ok") && !data.isNull("ok") -> data.optBoolean("ok")
        data.has("success") && !data.isNull("success") -> data.optBoolean("success")
        event.has("ok") && !event.isNull("ok") -> event.optBoolean("ok")
        event.has("success") && !event.isNull("success") -> event.optBoolean("success")
        else -> null
    }
    val count = when {
        data.has("count") && !data.isNull("count") -> data.optInt("count")
        event.has("count") && !event.isNull("count") -> event.optInt("count")
        else -> null
    }
    val done = (old ?: Step(id.ifEmpty { "$tool:${steps.size}" }, tool, "", ended - durationMs)).copy(
        target = old?.target?.takeIf { it.isNotEmpty() } ?: StepTools.stepTarget(args),
        ended = ended,
        ok = ok,
        count = count,
    )
    return if (old != null) {
        steps.toMutableList().apply { this[at] = done }
    } else {
        (steps + done).takeLast(STEP_LIMIT)
    }
}

internal fun stepLines(steps: List<Step>): List<StepLine> {
    val lines = mutableListOf<StepLine>()
    for (step in steps) {
        val (icon, label) = StepTools.toolName(step.tool)
        val state = when {
            step.ended == null -> StepState.RUNNING
            step.ok == false -> StepState.FAILED
            else -> StepState.DONE
        }
        val last = lines.lastOrNull()
        if (last != null && last.label == label && last.state != StepState.FAILED && state != StepState.FAILED) {
            val nextState = if (last.state == StepState.RUNNING) StepState.RUNNING else state
            val nextCount = if (last.count == null && step.count == null) null else (last.count ?: 0) + (step.count ?: 0)
            lines[lines.lastIndex] = last.copy(
                times = last.times + 1,
                target = step.target.ifEmpty { last.target },
                state = nextState,
                ended = if (nextState == StepState.RUNNING) null else step.ended,
                count = nextCount,
            )
            continue
        }
        lines += StepLine(
            id = step.id,
            icon = icon,
            label = label,
            target = step.target,
            times = 1,
            count = step.count,
            state = state,
            started = step.started,
            ended = step.ended,
        )
    }
    return lines
}

internal fun took(ms: Long): String {
    val total = (ms / 1000L).coerceAtLeast(0L)
    return if (total < 60L) {
        "${total}秒"
    } else {
        "${total / 60L}分${(total % 60L).toString().padStart(2, '0')}秒"
    }
}

@Composable
internal fun AnswerSteps(
    steps: List<Step>,
    startedAt: Long,
    running: Boolean,
    folded: Boolean,
    modifier: Modifier = Modifier,
    endedAt: Long? = null,
    phase: Phase? = null,
    detail: String? = null,
) {
    val context = LocalContext.current
    LaunchedEffect(context) { StepTools.load(context) }

    var now by remember { mutableLongStateOf(System.currentTimeMillis()) }
    var open by remember { mutableStateOf(false) }

    LaunchedEffect(running) {
        now = System.currentTimeMillis()
        if (!running) return@LaunchedEffect
        while (true) {
            delay(1000L)
            now = System.currentTimeMillis()
        }
    }

    val lines = remember(steps) { stepLines(steps) }
    val busy = lines.any { it.state == StepState.RUNNING }
    val thinking = running && !busy && !folded
    if (lines.isEmpty() && !thinking) return

    val baseStart = if (startedAt > 0L) startedAt else now
    val since = remember(steps, baseStart) {
        steps.fold(baseStart) { last, step -> maxOf(last, step.ended ?: 0L) }
    }
    val totalText = took((if (running) now else (endedAt ?: baseStart)) - baseStart)
    val shown = !folded || open
    val colors = MaterialTheme.colorScheme

    Column(
        modifier = modifier.fillMaxWidth().padding(vertical = 4.dp),
        verticalArrangement = Arrangement.spacedBy(4.dp),
    ) {
        if (folded) {
            Row(
                modifier = Modifier
                    .clickable(role = Role.Button) { open = !open }
                    .semantics { contentDescription = "${lines.size}手順・$totalText" }
                    .padding(vertical = 2.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Text(
                    if (open) "▾ " else "▸ ",
                    style = MaterialTheme.typography.labelMedium,
                    color = colors.onSurfaceVariant,
                )
                Text(
                    "${lines.size}手順・$totalText",
                    style = MaterialTheme.typography.labelMedium,
                    fontWeight = FontWeight.Medium,
                    color = colors.onSurfaceVariant,
                )
            }
        }
        if (shown) {
            Column(
                modifier = Modifier.fillMaxWidth(),
                verticalArrangement = Arrangement.spacedBy(4.dp),
            ) {
                lines.forEach { line ->
                    StepLineRow(line = line, now = now)
                }
                if (thinking) {
                    val label = if (!detail.isNullOrBlank() && readableJapanese.containsMatchIn(detail)) {
                        detail
                    } else {
                        (phase ?: Phase.THINKING).label
                    }
                    ThinkingRow(label = label, elapsed = took(now - since))
                }
            }
        }
    }
}

@Composable
private fun StepLineRow(line: StepLine, now: Long) {
    val colors = MaterialTheme.colorScheme
    val elapsed = took((line.ended ?: now) - line.started)
    val facts = buildList {
        if (line.times > 1) add("${line.times}回")
        if (line.count != null) add("${line.count}件")
        if (line.state == StepState.FAILED) add("できませんでした")
        if (line.state == StepState.RUNNING || (line.ended ?: 0L) - line.started >= 2000L) add(elapsed)
    }.joinToString("・")
    val tint = when (line.state) {
        StepState.FAILED -> colors.error
        StepState.RUNNING -> colors.primary
        StepState.DONE -> colors.onSurfaceVariant
    }

    Row(
        modifier = Modifier.fillMaxWidth().padding(horizontal = 2.dp, vertical = 1.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Box(modifier = Modifier.size(16.dp), contentAlignment = Alignment.Center) {
            when (line.state) {
                StepState.RUNNING -> CircularProgressIndicator(
                    modifier = Modifier.size(12.dp),
                    strokeWidth = 1.8.dp,
                    color = colors.primary,
                )
                StepState.FAILED -> Text("×", style = MaterialTheme.typography.labelMedium, color = colors.error)
                StepState.DONE -> Text("•", style = MaterialTheme.typography.labelMedium, color = colors.onSurfaceVariant)
            }
        }
        Spacer(Modifier.width(6.dp))
        Text(
            text = line.label,
            style = MaterialTheme.typography.bodySmall,
            color = tint,
            maxLines = 1,
            overflow = TextOverflow.Ellipsis,
        )
        if (line.target.isNotEmpty()) {
            Spacer(Modifier.width(6.dp))
            Text(
                text = line.target,
                modifier = Modifier.weight(1f, fill = false),
                style = MaterialTheme.typography.labelSmall,
                color = colors.onSurfaceVariant,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
            )
        } else {
            Spacer(Modifier.weight(1f))
        }
        if (facts.isNotEmpty()) {
            Spacer(Modifier.width(8.dp))
            Text(
                text = facts,
                style = MaterialTheme.typography.labelSmall,
                color = colors.onSurfaceVariant,
                maxLines = 1,
            )
        }
    }
}

@Composable
private fun ThinkingRow(label: String, elapsed: String) {
    val colors = MaterialTheme.colorScheme
    val transition = rememberInfiniteTransition(label = "thinking_pulse")
    val pulse by transition.animateFloat(
        initialValue = 0.65f,
        targetValue = 1f,
        animationSpec = infiniteRepeatable(
            animation = tween(900, easing = LinearEasing),
            repeatMode = RepeatMode.Reverse,
        ),
        label = "thinking_alpha",
    )
    Row(
        modifier = Modifier.fillMaxWidth().padding(horizontal = 2.dp, vertical = 1.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Box(modifier = Modifier.size(16.dp), contentAlignment = Alignment.Center) {
            CircularProgressIndicator(
                modifier = Modifier.size(12.dp),
                strokeWidth = 1.8.dp,
                color = colors.primary,
            )
        }
        Spacer(Modifier.width(6.dp))
        Text(
            text = label,
            modifier = Modifier.weight(1f).alpha(pulse),
            style = MaterialTheme.typography.bodySmall,
            color = colors.onSurfaceVariant,
            maxLines = 1,
            overflow = TextOverflow.Ellipsis,
        )
        Spacer(Modifier.width(8.dp))
        Text(
            text = elapsed,
            style = MaterialTheme.typography.labelSmall,
            color = colors.onSurfaceVariant,
            maxLines = 1,
        )
    }
}
