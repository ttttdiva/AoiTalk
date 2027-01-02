package com.aoitalk.mobile.operations

import com.aoitalk.mobile.*
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import org.json.JSONArray
import org.json.JSONObject
import java.util.UUID

/** Declaration IDs are server-owned. No command, executable, URI or target is sent back. */
internal data class AppRef(
    val id: String, val title: String, val permission: String, val project: String?,
) {
    val path = "/api/apps/" + segment(id)
    val query = project?.let { mapOf("project_id" to it) }.orEmpty()
    val runner get() = permission in setOf("runner", "developer", "maintainer", "admin")
    val canActivate get() = project == null && permission in setOf("maintainer", "admin")

    fun checkScope(client: MobileClient) {
        if (client.projectId.value != project) throw ProtocolError()
    }

    fun verifyRun(row: JSONObject, expectedId: String? = null): JSONObject {
        if (row.required("app_id") != id || row.stringOrNull("project_id") != project ||
            (expectedId != null && row.required("id") != expectedId) ||
            row.required("status") !in activeStatuses + terminalStatuses ||
            row.required("process_status") !in setOf("unknown", "not_started", "running", "exited") ||
            row.required("readiness_status") !in setOf("unknown", "not_required", "ready", "pending", "failed") ||
            row.required("mode") !in setOf("finite", "desktop", "service")
        ) throw ProtocolError()
        segment(row.required("id"))
        segment(row.required("action_id"))
        row.required("idempotency_key")
        row.required("release_id")
        return row
    }
}

internal val activeStatuses = setOf("unknown", "queued", "dispatching", "accepted", "starting", "running", "stopping")
internal val terminalStatuses = setOf("succeeded", "failed", "cancelled", "blocked")
internal val rejectedStatuses = setOf(400, 401, 403, 404, 405, 410, 415, 422)
private val fieldName = Regex("[a-z][a-z0-9_-]{0,63}")
private val valuePath = Regex("run[.](result|status)([.][a-zA-Z][a-zA-Z0-9_-]*)*")
private val uiKinds = setOf("stack", "card", "text", "button", "form", "select", "switch", "list", "table",
    "detail", "progress", "log", "result", "file")
private val inputKinds = setOf("text", "number", "select", "switch", "file")

private fun JSONObject.checkKeys(vararg keys: String) {
    if (this.keys().asSequence().any { it !in keys }) throw ProtocolError()
}

internal fun JSONObject.fieldOptions(): List<Pair<String, String>> = optionalRows("options").map {
    it.checkKeys("label", "value")
    it.required("value") to it.required("label")
}

private fun validateUi(root: JSONObject, actions: Set<String>) {
    fun validate(node: JSONObject, depth: Int) {
        if (depth > 64 || !fieldName.matches(node.required("id")) || node.required("kind") !in uiKinds)
            throw ProtocolError()
        node.checkKeys("id", "kind", "children", "fields", "columns", "label", "text", "name", "options",
            "data", "value", "value_path", "action_id", "target_key")
        node.stringOrNull("value_path")?.let { if (!valuePath.matches(it)) throw ProtocolError() }
        node.stringOrNull("action_id")?.let { if (it !in actions) throw ProtocolError() }
        node.fieldOptions()
        val names = mutableSetOf<String>()
        for (field in node.optionalRows("fields")) {
            field.checkKeys("name", "label", "kind", "required", "options")
            val name = field.required("name")
            if (!fieldName.matches(name) || !names.add(name) || field.required("kind") !in inputKinds)
                throw ProtocolError()
            field.required("label")
            if (field.has("required")) field.flag("required")
            field.fieldOptions()
        }
        node.optionalRows("columns").forEach { it.checkKeys("name", "label"); it.required("name"); it.required("label") }
        node.optionalRows("children").forEach { validate(it, depth + 1) }
    }
    validate(root, 0)
}

internal fun boundValue(node: JSONObject, run: JSONObject?): Any? {
    val path = node.stringOrNull("value_path")
        ?: return if (!node.isNull("value")) node.opt("value") else node.opt("data")
    if (!valuePath.matches(path)) throw ProtocolError()
    var value: Any? = run
    for (part in path.split('.').drop(1)) value = (value as? JSONObject)?.opt(part)
    return value
}

internal class Declaration(val app: AppRef, response: JSONObject) {
    val release = response.getJSONObject("release")
    val releaseId = release.required("id")
    val availability = response.getJSONObject("availability")
    val available = availability.flag("available") && release.required("status") == "published"
    val actions = response.getJSONArray("actions").objects().associateBy { it.required("action_id") }
    val latest = response.getJSONArray("latest_runs").objects().map { app.verifyRun(it) }
    val tree: JSONObject?

    init {
        response.checkKeys("app_id", "actions", "activation", "availability", "latest_runs", "release", "target", "ui")
        if (response.required("app_id") != app.id || actions.size != response.getJSONArray("actions").length())
            throw ProtocolError()
        val target = response.getJSONObject("target")
        target.required("target_key")
        release.required("version")
        for (descriptor in actions.values) {
            descriptor.checkKeys("action_id", "available", "capabilities", "description", "execution",
                "execution_target_id", "input_schema", "label", "output_schema", "target_key", "unavailable_reason")
            segment(descriptor.required("action_id"))
            descriptor.required("label")
            descriptor.required("execution_target_id")
            descriptor.required("target_key")
            descriptor.flag("available")
            descriptor.getJSONObject("input_schema")
            descriptor.getJSONObject("output_schema")
            val execution = descriptor.getJSONObject("execution")
            execution.checkKeys("kind", "mode", "command_key", "saved_action_id", "sha256", "contract_hash")
            if (execution.required("kind") !in setOf("target_command", "pc_saved_action") ||
                execution.required("mode") !in setOf("finite", "service", "desktop")) throw ProtocolError()
        }
        val ui = if (response.isNull("ui")) null else response.getJSONObject("ui")
        ui?.checkKeys("schema_version", "target_key", "root")
        if (ui != null && ui.get("schema_version") != 1) throw ProtocolError()
        tree = ui?.getJSONObject("root")?.also { validateUi(it, actions.keys) }
    }

    fun permits(actionId: String): Boolean =
        available && app.runner && actions[actionId]?.opt("available") == true
}

/** Keep the request identity for exact-key lookup, never the submitted values. */
internal data class PendingRun(val action: String, val key: String, val release: String) {
    fun encode() = JSONObject().put("action", action).put("key", key).put("release", release)
    fun verify(row: JSONObject) {
        if (row.required("action_id") != action || row.required("idempotency_key") != key ||
            row.required("release_id") != release) throw ProtocolError()
    }
}

internal class RuntimeActions(private val client: MobileClient, val app: AppRef) {
    private val slot = "apps.pending." + JSONArray(listOf(app.id, app.project ?: "")).toString()
    private val mutex = Mutex()

    private suspend fun pending(): Map<String, PendingRun> {
        val stored = client.readLocal(slot) ?: return emptyMap()
        return stored.getJSONArray("entries").objects().map {
            PendingRun(it.required("action"), it.required("key"), it.required("release"))
        }.associateBy { it.action }
    }

    private suspend fun save(rows: Collection<PendingRun>) {
        val entries = JSONArray()
        rows.forEach { entries.put(it.encode()) }
        client.writeLocal(slot, if (rows.isEmpty()) null else JSONObject().put("entries", entries))
    }

    suspend fun check(runs: List<JSONObject>, live: Boolean): Pair<List<JSONObject>, Set<String>> = mutex.withLock {
        app.checkScope(client)
        val unresolved = pending().toMutableMap()
        val observed = runs.associateBy { it.required("id") }.toMutableMap()
        if (live) {
            val initial = unresolved.size
            for (ticket in unresolved.values.toList()) {
                val row = runs.firstOrNull { it.stringOrNull("idempotency_key") == ticket.key }
                    ?: client.get(app.path + "/runs", app.query + ("idempotency_key" to ticket.key))
                        .rows("runs").singleOrNull() ?: continue
                ticket.verify(app.verifyRun(row))
                observed[row.required("id")] = row
                if (row.required("status") in terminalStatuses) unresolved.remove(ticket.action)
            }
            app.checkScope(client)
            if (initial != unresolved.size) save(unresolved.values)
        }
        return observed.values.toList() to unresolved.keys.toSet()
    }

    /** Explicit user recovery only. A late matching run takes precedence over clearing a receipt. */
    suspend fun clearIfAbsent(action: String) = mutex.withLock {
        app.checkScope(client)
        val current = pending().toMutableMap()
        val ticket = current[action] ?: return@withLock
        if (!client.online.value) throw ProtocolError()
        val matches = client.get(app.path + "/runs", app.query + ("idempotency_key" to ticket.key))
        if (matches.offline || matches.rows("runs").isNotEmpty()) throw RequestError(409)
        app.checkScope(client)
        current.remove(action)
        save(current.values)
    }

    suspend fun submit(binding: Declaration, action: String, input: JSONObject): String = mutex.withLock {
        app.checkScope(client)
        val pending = pending().toMutableMap()
        if (!client.online.value || binding.app != app || !binding.permits(action) || pending.containsKey(action))
            throw ProtocolError()
        val ticket = PendingRun(action, UUID.randomUUID().toString(), binding.releaseId)
        pending[action] = ticket
        save(pending.values)
        val row = try {
            app.checkScope(client)
            client.send(
                "POST", app.path + "/actions/" + segment(action) + "/runs",
                JSONObject().put("input", input), app.query, idempotencyKey = ticket.key,
            ).obj().getJSONObject("run")
        } catch (error: RequestError) {
            if (error.status in rejectedStatuses) {
                pending.remove(action)
                save(pending.values)
            }
            throw error
        }
        ticket.verify(app.verifyRun(row))
        if (row.required("status") in terminalStatuses) {
            pending.remove(action)
            save(pending.values)
        }
        row.required("id")
    }
}
