package com.aoitalk.mobile.settings

import com.aoitalk.mobile.JsonReply
import com.aoitalk.mobile.MobileClient
import com.aoitalk.mobile.ProtocolError
import com.aoitalk.mobile.RequestError
import com.aoitalk.mobile.sha256
import com.aoitalk.mobile.text
import java.io.IOException
import java.util.UUID
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import org.json.JSONArray
import org.json.JSONObject

internal const val SELECTION_ENDPOINT = "/api/settings/model-selection"
internal const val ROLES_ENDPOINT = "/api/model-roles"

internal class SaveUnconfirmed : Exception()

internal class ModelRead(
    val settings: ModelSettings,
    val pending: ModelUse? = null,
    val reconciled: ModelUse? = null,
)

/** This marker contains no configuration or model identifiers. A failed delivery
 * is resolved against the server, never replayed by the background sync engine. */
private class ModelReceipt(
    val id: String,
    val use: ModelUse,
    private val digest: String,
    private val previous: String,
) {
    fun json() = JSONObject().put("id", id).put("use", use.wire)
        .put("digest", digest).put("previous", previous)

    private fun matches(current: ModelSettings, direct: Boolean): Boolean {
        val value = if (use == ModelUse.Automation) {
            if (previous == current.catalog.revision) return false
            project(current.catalog.project)
        } else {
            val version = previous.toLong()
            if (current.roles.version <= version || direct && current.roles.version != version + 1) return false
            roles(current.roles.fingerprint(), current.roles.lists.getValue(use))
        }
        return digest == value
    }

    fun confirmed(current: ModelSettings) = matches(current, true)
    fun agrees(current: ModelSettings) = matches(current, false)

    companion object {
        private fun project(automation: AutomationChoice) = roleDigest(
            JSONObject().put("inherit", automation.inherit)
                .put("model", automation.choice?.key).put("price", automation.choice?.price?.wire)
        )

        private fun roles(document: String, routes: List<RoleRoute>) = roleDigest(
            JSONObject().put("document", document).put("costs", JSONArray(routes.map { it.price.wire }))
        )

        fun create(base: ModelSettings, draft: ModelDraft, request: JSONObject): ModelReceipt {
            val id = UUID.randomUUID().toString()
            if (draft.use == ModelUse.Automation) {
                return ModelReceipt(id, draft.use, project(requireNotNull(draft.project)), base.catalog.revision)
            }
            val digest = roles(roleDigest(request.getJSONObject("roles")), draft.order)
            return ModelReceipt(id, draft.use, digest, base.roles.version.toString())
        }

        fun parse(raw: JSONObject) = ModelReceipt(
            raw.text("id"), ModelUse.entries.single { it.wire == raw.text("use") },
            raw.text("digest"), raw.text("previous"),
        )
    }
}

/** A reader and writer for one verified, online administrator session. */
internal class ModelAccess(private val client: MobileClient, private val version: Long) {
    private val actor = client.userId
    private val server = client.server
    private val scope = client.scope
    private val epoch = client.permissionRevision.value
    private val slot = "model-selection.pending." + sha256(JSONArray(listOf(scope, server, actor)).toString().toByteArray())

    private fun guard() {
        if (client.role != "admin" || actor.isBlank() || server.isBlank() || scope.isBlank() ||
            client.userId != actor || client.scope != scope || client.server != server || version <= 0 ||
            client.permissionRevision.value != epoch) throw RequestError(403)
        if (!client.online.value) throw IOException()
    }

    private fun unpack(reply: JsonReply): JSONObject {
        guard()
        if (reply.offline) throw IOException()
        if (reply.status != 200) throw ProtocolError()
        return reply.obj()
    }

    suspend fun authorize() {
        guard()
        val data = unpack(client.get("/api/v2/session"))
        val user = data.optJSONObject("user") ?: throw RequestError(403)
        if (data.opt("authenticated") != true || user.opt("id") != actor || user.opt("role") != "admin" ||
            user.opt("password_reset_required") != false || user.modelVersion("session_version") != version
        ) throw RequestError(403)
    }

    private suspend fun fetch(): ModelSettings {
        authorize()
        val catalog = ModelCatalog.parse(unpack(client.get(SELECTION_ENDPOINT)))
        val roles = RoleDocument.parse(unpack(client.get(ROLES_ENDPOINT)))
        guard()
        return ModelSettings(catalog, roles)
    }

    private suspend fun marker(): ModelReceipt? {
        guard()
        val value = client.readLocal(slot)
        guard()
        // Older installations may have an unresolved receipt for the retired chat role.
        if (value?.opt("use") == "chat") {
            client.writeLocal(slot, null)
            return null
        }
        return value?.let(ModelReceipt::parse)
    }

    private suspend fun clear(receipt: ModelReceipt) {
        if (marker()?.id != receipt.id) throw RequestError(409)
        client.writeLocal(slot, null)
    }

    suspend fun read(acceptLatest: Boolean = false): ModelRead = writes.withLock {
        val current = fetch()
        authorize()
        val pending = marker() ?: return@withLock ModelRead(current)
        val matches = pending.agrees(current)
        if (matches || acceptLatest) {
            clear(pending)
            ModelRead(current, reconciled = pending.use.takeIf { matches })
        } else ModelRead(current, pending = pending.use)
    }

    suspend fun save(displayed: ModelSettings, draft: ModelDraft): ModelSettings = writes.withLock {
        guard()
        val current = fetch()
        if (marker() != null) throw SaveUnconfirmed()
        if (displayed.catalog.revision != current.catalog.revision ||
            displayed.catalog.project != current.catalog.project ||
            displayed.catalog.inherited != current.catalog.inherited ||
            displayed.catalog.locked != current.catalog.locked ||
            draft.use != ModelUse.Automation && (
                displayed.roles.version != current.roles.version ||
                    displayed.roles.fingerprint() != current.roles.fingerprint() ||
                    displayed.draft(draft.use) != current.draft(draft.use)
                )
        ) throw RequestError(409)
        val body = current.request(draft)
        val receipt = ModelReceipt.create(current, draft, body)
        val url = if (draft.use == ModelUse.Automation) SELECTION_ENDPOINT else ROLES_ENDPOINT
        // The user's confirmation refers to the choices displayed on entry.
        // Do not silently accept fresh paid choices or remove another role.
        if (roleDigest(displayed.request(draft)) != roleDigest(body)) throw RequestError(409)
        authorize()
        client.writeLocal(slot, receipt.json())
        if (marker()?.id != receipt.id) throw RequestError(409)
        val reply = try {
            client.send("PUT", url, body)
        } catch (e: CancellationException) {
            throw e
        } catch (e: RequestError) {
            if (e.status !in setOf(400, 401, 403, 404, 409, 412, 422, 429)) throw SaveUnconfirmed()
            clear(receipt)
            throw e
        } catch (_: Exception) {
            throw SaveUnconfirmed()
        }
        try {
            val response = unpack(reply)
            val saved = if (draft.use == ModelUse.Automation) {
                current.copy(catalog = ModelCatalog.parse(response))
            } else current.copy(roles = RoleDocument.parse(response))
            if (!receipt.confirmed(saved)) throw SaveUnconfirmed()
            authorize()
            clear(receipt)
            saved
        } catch (e: CancellationException) {
            throw e
        } catch (e: RequestError) {
            if (e.status == 401 || e.status == 403) throw e
            throw SaveUnconfirmed()
        } catch (_: Exception) {
            throw SaveUnconfirmed()
        }
    }

    companion object {
        // Serialise the foreground editor and a recreated Activity around the marker.
        private val writes = Mutex()
    }
}
