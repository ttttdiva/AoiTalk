package com.aoitalk.mobile.operations

import com.aoitalk.mobile.*
import org.json.JSONArray
import org.json.JSONObject
import java.time.OffsetDateTime

internal data class PriorityKey(val use: String, val ledger: String)

internal fun JSONObject.priorityKey() = PriorityKey(required("use"), required("ledger_id"))

internal data class BatchDraft(
    val mode: String,
    val ids: Set<String> = emptySet(),
    val uses: Set<String> = emptySet(),
    val all: Boolean = false,
    val direction: String = if (mode == "set") "prefer" else "keep",
    val rank: String = if (mode == "set") "1" else "",
    val ranks: Map<PriorityKey, String> = emptyMap(),
    val period: String = if (mode == "set") "24" else "keep",
    val custom: String = "",
    val reason: String = "",
    val replace: Boolean = false,
) {
    val limit get() = if (mode == "set") 200 else 2200

    fun pairs(rules: List<JSONObject>): List<PriorityKey> = if (mode == "set") {
        (if (all) priorityUses.map { it.first } else uses).flatMap { use -> ids.map { PriorityKey(use, it) } }
    } else rules.filter { it.required("id") in ids }.map { it.priorityKey() }

    fun request(rules: List<JSONObject>, now: OffsetDateTime): JSONObject? {
        if (ids.size !in 1..limit) return null
        val input = JSONObject().put("action", mode)
        if (mode == "set") {
            if ((!all && uses.isEmpty()) || uses.any { use -> priorityUses.none { it.first == use } }) return null
            input.put("ledger_ids", JSONArray(ids)).put("all_uses", all)
                .put("uses", JSONArray(if (all) emptySet() else uses)).put("replace_existing", replace)
        } else {
            if (mode !in setOf("edit", "clear") || pairs(rules).size != ids.size) return null
            input.put("rule_ids", JSONArray(ids))
            if (mode == "clear") return input
        }
        if (direction != "keep") input.put("direction", direction)
        if (direction != "avoid") {
            if (rank.isNotBlank() || mode == "set") {
                input.put("rank", rank.toIntOrNull()?.takeIf { it in 1..10000 } ?: return null)
            }
            val overrides = JSONObject()
            for (key in pairs(rules)) {
                val text = ranks[key]?.takeIf { it.isNotBlank() } ?: continue
                val value = text.toIntOrNull()?.takeIf { it in 1..10000 } ?: return null
                val group = overrides.optJSONObject(key.use) ?: JSONObject()
                overrides.put(key.use, group.put(key.ledger, value))
            }
            if (overrides.length() > 0) input.put("ranks", overrides)
        }
        when (period) {
            "keep" -> if (mode == "set") return null
            "reset" -> input.put("until_reset", true)
            else -> input.put("expires_at", deadline(period, custom, now) ?: return null)
        }
        if (reason.length > 500) return null
        if (reason.isNotBlank()) input.put("reason", reason.trim())
        if (mode == "edit" && input.length() == 2) return null
        return input
    }
}

/** Keep the exact preview input, including absolute expiry, across the confirmation step. */
internal class BatchPreview(input: JSONObject, response: JSONObject) {
    private val wire = input.toString()
    private val token = response.required("preview_token")
    val targets = response.getJSONArray("targets").objects()
    val excluded = response.getJSONArray("excluded").objects()
    val conflicts = response.getJSONArray("conflicts").objects()
    private val resetRequested = input.optBoolean("until_reset")
    private val retainedResets = if (input.has("expires_at")) emptySet() else
        conflicts.filter { it.optBoolean("until_reset") }.mapNotNull { it.stringOrNull("id") }.toSet()

    fun untilReset(target: JSONObject): Boolean = resetRequested || target.stringOrNull("existing_id") in retainedResets

    init {
        if (response.flag("applied")) throw ProtocolError()
        val ledgers = input.strings("ledger_ids").toSet()
        val ids = input.strings("rule_ids").toSet()
        val uses = if (input.optBoolean("all_uses")) priorityUses.map { it.first } else input.strings("uses")
        val seen = mutableSetOf<PriorityKey>()
        for (row in targets) {
            val key = row.priorityKey()
            val allowed = if (input.opt("action") == "set") {
                key.ledger in ledgers && key.use in uses && (input.optBoolean("replace_existing") || row.isNull("existing_id"))
            } else row.stringOrNull("existing_id") in ids
            if (!allowed || !seen.add(key) || row.stringOrNull("expires_at") == null) throw ProtocolError()
        }
    }

    fun confirmation(): JSONObject {
        require(targets.isNotEmpty())
        return JSONObject(wire).put("preview_token", token)
    }

    fun verify(response: JSONObject) {
        if (!response.flag("applied") || response.getJSONArray("targets").objects().map { it.priorityKey() }.toSet()
            != targets.map { it.priorityKey() }.toSet()) throw ProtocolError()
    }
}

internal suspend fun requestPriorities(client: MobileClient, request: JSONObject): JSONObject {
    verifiedAccount(client)
    return client.send("POST", "$RULES/batch", request).obj()
}
