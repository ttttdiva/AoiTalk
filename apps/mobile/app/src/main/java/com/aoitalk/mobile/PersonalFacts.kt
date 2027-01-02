package com.aoitalk.mobile

import org.json.JSONObject
import java.time.LocalDate
import java.util.UUID

private const val MEMORIES = "/api/memories"
internal const val FACT_LIMIT = 100
private val forbiddenTypes = setOf(Character.CONTROL.toInt(), Character.SURROGATE.toInt(), Character.FORMAT.toInt())

internal data class PersonalFact(
    val category: String = "", val name: String = "", val value: String = "", val observed: String = "",
) {
    fun trimmed() = PersonalFact(category.trim(), name.trim(), value.trim(), observed.trim())

    fun problem(previous: PersonalFact? = null): String? {
        for ((label, input, limit) in listOf(Triple("分類", category, 48), Triple("項目", name, 80), Triple("内容", value, 500))) {
            if (input.isBlank()) return "$label を入力してください。"
            if (input.codePointCount(0, input.length) > limit) return "$label は $limit 文字以内で入力してください。"
            if (input.codePoints().anyMatch { Character.getType(it) in forbiddenTypes }) return "$label に使用できない文字があります。"
        }
        if (observed.isNotEmpty() && (observed.length != 10 || !runCatching {
                LocalDate.parse(observed).year in 1..9999
            }.getOrDefault(false))) return "確認日は「2026-12-01」の形式で入力してください。"
        if (previous != null && observed < previous.observed) return "確認日は前回の確認日以降にしてください。"
        return null
    }

    fun json() = JSONObject().put("category", category).put("field", name).put("value", value)
        .also { if (observed.isNotEmpty()) it.put("observed_on", observed) }
}

internal data class PersonalRecord(
    val id: String, val version: Int, val fact: PersonalFact, val source: String,
    val status: String, val recorded: String, val identity: String,
)

internal data class PersonalPage(val records: List<PersonalRecord>, val more: Boolean)
internal class UnsupportedPersonalFacts : Exception()

private fun parseRecord(row: JSONObject, actor: String, history: Boolean): PersonalRecord {
    if (actor.isBlank() || row.opt("user_id") != actor || row.opt("scope_id") != actor ||
        row.opt("scope_type") != "user" || row.opt("memory_type") != "fact") throw RequestError(403)
    val status = row.text("status")
    if (!history && status != "active") throw ProtocolError()
    val id = row.text("id")
    if (runCatching { UUID.fromString(id).toString() }.getOrNull() != id) throw ProtocolError()
    val info = row.getJSONObject("structured_data").getJSONObject("personal_fact")
    val fact = PersonalFact(info.text("category"), info.text("field"), info.text("value"),
        if (info.has("observed_on")) info.text("observed_on") else "")
    val identity = row.text("dedupe_key")
    if (!identity.startsWith("personal-fact:") || fact.problem() != null) throw ProtocolError()
    val evidence = row.optJSONArray("evidence_refs")
    val edited = evidence != null && (0 until evidence.length()).any {
        evidence.optJSONObject(it)?.opt("type") == "manual_update"
    }
    return PersonalRecord(id, row.positive("version"), fact, if (edited) "manual_update" else row.text("source_type"), status,
        row.stringOrNull("created_at") ?: row.text("updated_at"), identity)
}

/** An editor belongs to one signed-in account and one grant generation. No outbox or HTTP cache. */
internal class PersonalFacts(private val client: MobileClient, private val changed: suspend (String?) -> Unit = {}) {
    private val actor = client.userId
    private val permission = client.permissionRevision.value
    private var current: PersonalPage? = null

    private fun checkAccess() {
        if (actor.isBlank() || client.userId != actor || permission != client.permissionRevision.value)
            throw RequestError(403)
        if (!client.online.value) throw java.io.IOException()
    }

    private suspend fun authorize() {
        checkAccess()
        val reply = client.get("/api/capabilities")
        checkAccess()
        if (reply.offline || reply.obj().opt("profile") != "personal" ||
            reply.obj().optJSONObject("user")?.opt("id") != actor) throw RequestError(403)
    }

    suspend fun readPersonalFacts(history: Boolean, offset: Int): PersonalPage {
        current = null
        require(offset >= 0)
        authorize()
        val query = mapOf("scope" to "user", "personal_facts_only" to "true", "limit" to FACT_LIMIT.toString(),
            "offset" to offset.toString(), "include_history" to history.toString())
        val response = client.get(MEMORIES, query)
        checkAccess()
        val page = response.obj()
        // Servers predating this filter can return ordinary memories even for the same query.
        if (!page.has("has_more") && page.opt("success") == true) throw UnsupportedPersonalFacts()
        if (response.offline || page.opt("success") != true || page.opt("has_more") !is Boolean) throw ProtocolError()
        val rows = page.getJSONArray("memories").objects().map { parseRecord(it, actor, history) }
        val more = page.getBoolean("has_more")
        if (rows.size > FACT_LIMIT || (more && rows.size != FACT_LIMIT) ||
            rows.distinctBy { it.id }.size != rows.size) throw ProtocolError()
        return PersonalPage(rows, more).also { if (!history) current = it }
    }

    suspend fun savePersonalFact(previous: PersonalRecord?, fact: PersonalFact, request: String): PersonalRecord {
        val page = current ?: throw RequestError(409)
        require(fact == fact.trimmed() && fact.problem(previous?.fact) == null)
        if (previous != null) {
            if (previous !in page.records || previous.fact.category != fact.category || previous.fact.name != fact.name)
                throw RequestError(409)
        }
        authorize()
        if (page !== current) throw RequestError(409)
        val data = JSONObject().put("structured_data", JSONObject().put("personal_fact", fact.json()))
        val reply = if (previous == null) {
            client.send("POST", MEMORIES, data.put("scope", "user").put("memory_type", "fact")
                .put("create_only", true).put("idempotency_key", request))
        } else {
            client.send("PATCH", "$MEMORIES/" + segment(previous.id), data.put("version", previous.version))
        }
        checkAccess()
        val receipt = reply.obj()
        if (reply.offline || receipt.opt("success") != true) throw ProtocolError()
        val saved = parseRecord(receipt.getJSONObject("memory"), actor, history = false)
        if (receipt.opt("memory_id") != saved.id || saved.fact != fact || (previous != null &&
                (receipt.opt("replaced_id") != previous.id || saved.version != previous.version + 1 ||
                    saved.identity != previous.identity || saved.id == previous.id))) throw ProtocolError()
        current = null
        changed(previous?.id)
        return saved
    }

    suspend fun forget(previous: PersonalRecord) {
        val page = current ?: throw RequestError(409)
        if (previous !in page.records) throw RequestError(409)
        authorize()
        if (page !== current) throw RequestError(409)
        val reply = client.send("DELETE", "$MEMORIES/" + segment(previous.id),
            query = mapOf("version" to previous.version.toString()))
        checkAccess()
        val receipt = reply.obj()
        if (reply.offline || receipt.opt("success") != true || receipt.opt("operation") != "forgotten" ||
            receipt.opt("memory_id") != previous.id) throw ProtocolError()
        current = null
        changed(previous.id)
    }
}
