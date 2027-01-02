package com.aoitalk.mobile.character

import com.aoitalk.mobile.ProtocolError
import com.aoitalk.mobile.RequestError
import com.aoitalk.mobile.chat.isPrivateSurface
import com.aoitalk.mobile.objects
import com.aoitalk.mobile.stringOrNull
import com.aoitalk.mobile.text
import org.json.JSONArray
import org.json.JSONObject
import java.util.UUID

internal val traits = linkedMapOf(
    "openness" to "開放性", "conscientiousness" to "計画性", "extraversion" to "社交性",
    "agreeableness" to "協調性", "neuroticism" to "不安の感じやすさ",
)
internal val categories = linkedMapOf(
    "episodic" to "出来事", "semantic" to "知識", "social" to "対人",
    "emotional" to "感情", "reflective" to "内省", "prospective" to "将来",
)
internal val emotions = mapOf("joy" to "喜び", "sadness" to "悲しみ", "anger" to "怒り",
    "fear" to "恐れ", "affection" to "親しみ", "embarrassment" to "恥ずかしさ", "curiosity" to "好奇心")
internal val attitudes = mapOf("trust" to "信頼", "affection" to "好意", "resentment" to "反感")
internal val basis = mapOf("observed" to "目撃", "hearsay" to "伝聞", "suspicion" to "疑念",
    "assumption" to "思い込み", "secret" to "秘密")

internal fun validId(value: String): Boolean = value.length == 36 &&
    runCatching { UUID.fromString(value).toString() == value }.getOrDefault(false)

internal fun JSONObject.identity(name: String): String = stringOrNull(name)?.takeIf(::validId) ?: throw ProtocolError()
private fun JSONObject.flag(key: String): Boolean = opt(key) as? Boolean ?: throw ProtocolError()
private fun JSONObject.counter(name: String, minimum: Long = 0, maximum: Long = Long.MAX_VALUE): Long {
    val value = when (val raw = opt(name)) {
        is Int -> raw.toLong()
        is Long -> raw
        else -> throw ProtocolError()
    }
    return value.takeIf { it in minimum..maximum } ?: throw ProtocolError()
}
private fun JSONObject.score(name: String) = counter(name, 0, 100).toInt()
private fun JSONArray.strings() = List(length()) { get(it) as? String ?: throw ProtocolError() }

internal data class Persona(val id: String, val slug: String, val name: String)
internal data class Conversation(val id: String, val title: String, val group: Boolean, val slug: String)
internal data class ConversationPage(val items: List<Conversation>, val next: Int?)

internal fun decodeConversations(
    data: JSONObject, owner: String, project: String?, offset: Int,
): ConversationPage {
    if (!data.flag("success")) throw ProtocolError()
    val rows = data.getJSONArray("conversations").objects().filter { row ->
        row.opt("user_id") == owner && row.isNull("deleted_at") && row.opt("local") != true &&
            !isPrivateSurface(row) &&
            (project == null || project == row.opt("project_id"))
    }.mapNotNull { row ->
        val id = row.stringOrNull("id")?.takeIf(::validId) ?: return@mapNotNull null
        Conversation(id, row.stringOrNull("title") ?: "無題の会話", row.opt("is_group_chat") == true,
            row.stringOrNull("character_name").orEmpty())
    }
    // ACL filtering can leave a whole raw page empty. Follow the server offset.
    val next = if (data.flag("has_more")) data.counter("next_offset", offset + 1L, Int.MAX_VALUE.toLong()).toInt() else null
    return ConversationPage(rows, next)
}

internal fun decodePeople(data: JSONObject): List<Persona> {
    val rows = data.getJSONArray("characters").objects().map { row ->
        Persona(row.identity("id"), row.stringOrNull("slug") ?: throw ProtocolError(),
            row.stringOrNull("name") ?: throw ProtocolError())
    }
    if (rows.distinctBy { it.id }.size != rows.size) throw ProtocolError()
    return rows
}

internal fun preselect(rows: List<Persona>, requested: String?): Persona? =
    if (requested.isNullOrBlank()) rows.singleOrNull()
    else rows.singleOrNull { it.id == requested || it.slug == requested }

internal data class Policy(
    val enabled: Boolean,
    val present: Boolean,
    val values: Map<String, Int>,
    val fixed: Set<String>,
    val development: Boolean,
    val budget: Int,
    val auto: Boolean,
    val interval: Int,
) {
    /**
     * [base] is the policy as the server returned it. The server replaces the
     * whole policy, so fields this screen does not edit (engine, Vellium
     * settings, tools, analysis model) are sent back unchanged.
     */
    fun encode(group: Boolean, base: JSONObject? = null): JSONObject {
        require(present || group)
        require(values.keys.all { it in traits } && values.values.all { it in 0..100 })
        require(fixed.all { it in traits } && budget in 0..8192 && interval in 1..32)
        val target = base?.let { JSONObject(it.toString()) } ?: JSONObject()
        return target.put("enabled", enabled).put("present", present)
            .put("traits", JSONObject(values)).put("locked_traits", JSONArray(fixed.toList()))
            .put("development_enabled", development).put("budget_chars", budget)
            .put("analyze_automatically", auto).put("interval", interval)
    }

    companion object {
        fun decode(data: JSONObject, group: Boolean): Policy {
            val values = data.getJSONObject("traits")
            val locks = data.getJSONArray("locked_traits").strings()
            if (locks.distinct().size != locks.size || locks.any { it !in traits }) throw ProtocolError()
            val present = data.flag("present")
            if (!group && !present) throw ProtocolError()
            val scores = values.keys().asSequence().associateWith {
                if (it !in traits) throw ProtocolError()
                values.score(it)
            }
            return Policy(data.flag("enabled"), present, scores, locks.toSet(),
                data.flag("development_enabled"), data.counter("budget_chars", 0, 8192).toInt(),
                data.flag("analyze_automatically"), data.counter("interval", 1, 32).toInt())
        }
    }
}

internal data class Origin(
    val id: String, val revision: Long, val role: String, val time: String, val versions: Long,
    val pinned: Boolean, val forgotten: Boolean, val visible: Boolean, val changes: List<JSONObject>,
) {
    val inspectable get() = visible && !forgotten
    val editable get() = inspectable && changes.size <= 64

    fun corrected(index: Int, text: String, category: String, confidence: Int, importance: Int): List<JSONObject> {
        require(editable && index in 0..changes.size && text.isNotBlank() && text.toByteArray().size <= 4096)
        val old = changes.getOrNull(index)
        val record = old?.let { JSONObject(it.toString()) } ?: JSONObject().put("kind", "memory")
        require(record.text("kind") in setOf("memory", "goal", "reflection", "belief"))
        record.put("text", text)
        if (record.text("kind") == "memory") {
            require(category in categories && importance in 0..100 && confidence in 0..100)
            record.put("category", category).put("importance", importance).put("confidence", confidence)
        }
        val copy = changes.toMutableList()
        if (index == copy.size) {
            require(copy.size < 64)
            copy.add(record)
        } else copy[index] = record
        return copy
    }

    fun toggleGoal(index: Int): List<JSONObject> {
        require(editable && index in changes.indices)
        val previous = changes[index]
        require(previous.text("kind") == "goal")
        return changes.toMutableList().apply {
            this[index] = JSONObject(previous.toString()).put("completed", !previous.flag("completed"))
        }
    }
}

internal data class CharacterState(
    val owner: String, val session: String, val person: Persona, val group: Boolean,
    val generation: Long, val policy: Policy, val status: String,
    val origins: List<Origin>, val state: JSONObject?, val notes: String,
    /** The policy exactly as received, so a save keeps the fields this screen does not show. */
    val policySource: JSONObject? = null,
    /** classic or vellium. */
    val engine: String = "classic",
    /** The Vellium inspector view (projection.vellium); null when the engine is classic or stopped. */
    val vellium: JSONObject? = null,
) {
    fun encode(change: Change): JSONObject {
        val result = JSONObject().put("generation", generation)
        if (change is Change.Settings) return result.put("policy", change.policy.encode(group, change.source ?: policySource))
        require(policy.enabled)
        if (change === Change.Analyze) {
            require(policy.present && origins.lastOrNull()?.let { it.role == "assistant" && it.inspectable } == true)
            return result
        }
        change as Change.Edit
        val source = origins.singleOrNull { it === change.origin } ?: throw ProtocolError()
        val observation = JSONObject().put("message_id", source.id).put("revision", source.revision)
        when (change) {
            is Change.Pin -> {
                require(source.inspectable)
                observation.put("pinned", !source.pinned)
            }
            is Change.Forget -> {
                require(source.inspectable || source.forgotten)
                observation.put("forgotten", !source.forgotten)
            }
            is Change.Replace -> {
                require(source.editable && change.changes.size <= 64)
                observation.put("changes", JSONArray(change.changes))
            }
        }
        return result.put("observation", observation)
    }
}

internal sealed interface Change {
    /** [source] is the received policy with the engine, Vellium and tool settings edited. */
    data class Settings(val policy: Policy, val source: JSONObject? = null) : Change
    data object Analyze : Change
    sealed interface Edit : Change { val origin: Origin }
    data class Pin(override val origin: Origin) : Edit
    data class Forget(override val origin: Origin) : Edit
    data class Replace(override val origin: Origin, val changes: List<JSONObject>) : Edit
}

internal fun decodeState(data: JSONObject, actor: String, session: String, speaker: Persona): CharacterState {
    val subject = data.getJSONObject("character")
    if (subject.opt("owner_id") != actor || subject.identity("session_id") != session ||
        subject.identity("character_id") != speaker.id || subject.opt("slug") != speaker.slug) throw RequestError(403)
    val group = subject.flag("group")
    val policy = Policy.decode(data.getJSONObject("policy"), group)
    val generation = data.counter("generation")
    val status = data.text("analysis_status")
    if (status !in setOf("idle", "running", "completed", "failed")) throw ProtocolError()
    val projection = data.optJSONObject("projection")
    val records = data.getJSONArray("sources").objects()
    if (policy.enabled != (projection != null) || (!policy.enabled && records.isNotEmpty())) throw ProtocolError()
    val visible = projection?.getJSONArray("visible_message_ids")?.strings()?.toSet().orEmpty()
    val origins = records.map { row ->
        val id = row.identity("message_id")
        val available = row.flag("visible")
        val forgotten = row.flag("forgotten")
        val changes = row.getJSONArray("changes").objects()
        if (available != (id in visible) || (!available || forgotten) && changes.isNotEmpty()) throw ProtocolError()
        row.counter("generation", 1, generation)
        Origin(id, row.counter("revision", 1), row.text("role"), row.text("created_at"),
            row.counter("versions", 1), row.flag("pinned"), forgotten, available, changes)
    }
    val authorized = origins.filter { it.inspectable }.associate { it.id to it.revision }
    if (origins.distinctBy { it.id }.size != origins.size || authorized.keys != visible) throw ProtocolError()
    val state = projection?.getJSONObject("state")
    if (projection != null && state != null) {
        val scope = projection.getJSONObject("scope")
        if (scope.opt("owner_id") != actor || scope.opt("conversation_id") != session ||
            scope.stringOrNull("branch_id") == null || projection.opt("character_id") != speaker.id) throw RequestError(403)
        // Never render an event attributed to a hidden or superseded message.
        fun validate(row: JSONObject) {
            val src = row.getJSONObject("source")
            if (authorized[src.identity("message_id")] != src.counter("revision", 1)) throw ProtocolError()
        }
        for (name in listOf("memories", "beliefs", "reflections", "development")) {
            state.getJSONArray(name).objects().forEach(::validate)
        }
        val goals = state.getJSONObject("goals")
        goals.keys().forEach { validate(goals.getJSONObject(it)) }
        for (name in listOf("relationships", "emotions", "traits")) state.getJSONObject(name)
        if (!state.getDouble("mood").isFinite()) throw ProtocolError()
    }
    val rawPolicy = data.getJSONObject("policy")
    val engine = if (rawPolicy.opt("engine") == "vellium") "vellium" else "classic"
    return CharacterState(actor, session, speaker.copy(name = subject.text("name")), group, generation,
        policy, status, origins, state, projection?.text("notes").orEmpty(), JSONObject(rawPolicy.toString()),
        engine, projection?.optJSONObject("vellium")?.takeIf { engine == "vellium" })
}
