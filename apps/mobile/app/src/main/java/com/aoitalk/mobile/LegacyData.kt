package com.aoitalk.mobile

import android.content.Context
import android.database.Cursor
import android.database.sqlite.SQLiteDatabase
import com.aoitalk.mobile.docs.ARCHIVE_SCHEMA
import com.aoitalk.mobile.docs.LegacyTarget
import com.aoitalk.mobile.docs.authorizeEdit
import com.aoitalk.mobile.docs.intentStorageKey
import com.aoitalk.mobile.docs.legacyTarget
import com.aoitalk.mobile.docs.initialCreate
import com.aoitalk.mobile.docs.privateId
import com.aoitalk.mobile.docs.privateProject
import com.aoitalk.mobile.docs.privateSession
import com.aoitalk.mobile.docs.privateTask
import com.aoitalk.mobile.docs.membershipMatches
import com.aoitalk.mobile.docs.previousAppearance
import com.aoitalk.mobile.docs.requireLegacyActor
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.security.KeyStore
import java.util.Base64
import javax.crypto.Cipher
import javax.crypto.spec.GCMParameterSpec

internal const val LEGACY_CHECKED = "app:upgrade-complete"

/** Private to the signed in-place update. No record is exported or removed. */
private enum class LegacyKey(val storage: String) {
    Address("aoitalk_api_url"),
    Actor("aoitalk_auth_actor_v1"),
    Pins("aoitalk_server_identity_pins_v1"),
    Mode("aoitalk_auth_mode"),
    Power("aoitalk_server_power_settings_v1"),
    Routes("aoitalk_network_endpoint_routing"),
    Session("aoitalk_access_token"),
    Gateway("aoitalk_gateway_auth_v1." + sha256(("$PORTAL/\u0000$SERVICE\u0000at\u0000$CLIENT_ID").toByteArray())),
}

internal fun previousPin(serialized: String, server: String): String? {
    val state = JSONObject(serialized)
    require(state.getInt("version") == 1)
    val matches = state.getJSONArray("pins").objects().filter { row ->
        val urls = row.getJSONArray("fingerprints")
        (0 until urls.length()).any { urls.getString(it) == server }
    }
    if (matches.isEmpty()) return null
    val pin = matches.single()
    val key = Base64.getUrlDecoder().decode(pin.text("publicKey"))
    require(key.size == 32 && sha256(key) == pin.text("serverId"))
    return pin.text("serverId")
}

internal fun sameLegacyOwner(
    url: String, user: String, fingerprint: String, actor: JSONObject, pinned: String?,
): Boolean = pinned != null && pinned == fingerprint && actor.opt("user_id") == user &&
    actor.opt("serverFingerprint") == url && user.isNotBlank()

internal fun acceptsUpgrade(
    applicationId: String, debug: Boolean, current: String, expected: String,
    firstInstall: Long, lastUpdate: Long,
): Boolean =
    !debug && applicationId == "com.aoitalk.mobile" && firstInstall > 0L && lastUpdate > firstInstall &&
        current == expected

internal fun validatedClaims(claims: JSONObject, owner: Account, now: Long): Long {
    require(claims.opt("type") == "access" && claims.opt("user_id") == owner.userId)
    require(claims.opt("username") == owner.username && claims.opt("role") == owner.role)
    require(claims.opt("password_reset_required") == false && claims.opt("session_version") is Number)
    require(claims.getLong("session_version") > 0 && claims.opt("exp") is Number && claims.opt("iat") is Number)
    require(claims.getLong("iat") <= now && claims.getLong("exp") > now + 20)
    return claims.getLong("session_version")
}

internal fun conversationFromDraftKey(key: String, server: String, user: String): String? {
    val prefix = "aoitalk_chat_composer_draft_v1:"
    if (!key.startsWith(prefix)) return null
    return runCatching {
        val encoded = java.net.URLDecoder.decode(key.removePrefix(prefix), "UTF-8")
        val fields = JSONArray(encoded)
        require(fields.length() == 3 && fields.getString(0) == server && fields.getString(1) == user)
        fields.getString(2).takeIf { it.isNotBlank() }
    }.getOrNull()
}

internal fun eligiblePending(metadata: JSONObject, actor: Account): Boolean =
    metadata.opt("dispatch_auth_scope") == "auth:" + actor.userId &&
        metadata.opt("dispatch_server_fingerprint") == actor.origin.originName() &&
        metadata.opt("local_only") == true && metadata.opt("pending") == true &&
        metadata.opt("anonymous_only") != true && metadata.opt("direct_cloud") != true &&
        metadata.opt("delivery_route") != "direct"

internal fun pendingOwnerMatches(session: JSONObject, actor: String, expectedId: String, project: String?): Boolean =
    session.opt("id") == expectedId && session.opt("user_id") == actor &&
        session.has("project_id") && session.stringOrNull("project_id") == project &&
        session.isNull("deleted_at")

/** A permission change or a missing online response always hides historical conversation data. */
internal suspend fun AuthenticatedClient.checkLegacySession(sessionId: String, projectId: String?) {
    val response = get("/api/conversations/" + segment(sessionId))
    val current = response.obj().optJSONObject("session") ?: response.obj()
    if (response.offline || !pendingOwnerMatches(current, userId, sessionId, projectId)) throw RequestError(403)
    if (projectId != null) {
        val detail = get("/api/projects/" + segment(projectId))
        val project = detail.obj().optJSONObject("project") ?: detail.obj()
        if (detail.offline || project.opt("id") != projectId || !granted(project, userId, role, "read")) {
            throw RequestError(403)
        }
    }
}

internal class ExistingMobile(private val context: Context) {
    private val prefs = context.getSharedPreferences("SecureStore", Context.MODE_PRIVATE)

    private fun read(key: LegacyKey): String? = read(key.storage)

    private fun read(key: String): String? {
        val raw = prefs.getString("key_v1-" + key, null) ?: prefs.getString(key, null) ?: return null
        val data = JSONObject(raw)
        require(data.text("scheme") == "aes" && !data.optBoolean("requireAuthentication"))
        require(data.optString("keystoreAlias", "key_v1") == "key_v1")
        val algorithm = "AES/GCM/NoPadding"
        val suffix = if (data.optBoolean("usesKeystoreSuffix")) ":keystoreUnauthenticated" else ""
        val keys = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }
        val entry = keys.getEntry("$algorithm:key_v1$suffix", null) as? KeyStore.SecretKeyEntry
            ?: throw IdentityError()
        val bits = data.getInt("tlen").also { require(it in 96..128) }
        val cipher = Cipher.getInstance(algorithm)
        cipher.init(Cipher.DECRYPT_MODE, entry.secretKey,
            GCMParameterSpec(bits, Base64.getDecoder().decode(data.text("iv"))))
        return String(cipher.doFinal(Base64.getDecoder().decode(data.text("ct"))), Charsets.UTF_8)
    }

    fun isAnonymous(): Boolean = isSignedUpdate() && read(LegacyKey.Mode) == "anonymous"
    /** An anonymous preference alone is insufficient during an interrupted sign-out. */
    internal fun guestSource(): File? {
        if (!isAnonymous()) return null
        for (key in listOf(LegacyKey.Actor, LegacyKey.Session)) {
            if (prefs.contains(key.storage) || prefs.contains("key_v1-" + key.storage)) return null
        }
        return context.legacyDatabase().takeIf { it.isFile }
    }

    internal fun neverSynced(db: SQLiteDatabase, table: String, id: String): Boolean {
        if (!db.isReadOnly || db.hasRemoteEvidence(table, id)) return false
        for (journal in listOf("outbox", "outbox_discard_log")) {
            if (!db.has(journal) || !db.columns(journal).containsAll(setOf("table_name", "entity_id"))) return false
            if (db.rawQuery("SELECT 1 FROM $journal WHERE table_name=? AND entity_id=? LIMIT 1",
                arrayOf(table, id)).use { it.moveToFirst() }) return false
        }
        return true
    }

    fun address(): String? = read(LegacyKey.Address)?.let { serverUrl(it).originName() }
    fun pin(origin: String): String? = read(LegacyKey.Pins)?.let { previousPin(it, origin) }

    @Suppress("DEPRECATION")
    private fun isSignedUpdate(): Boolean {
        if (BuildConfig.DEBUG || context.packageName != "com.aoitalk.mobile") return false
        val info = context.packageManager.getPackageInfo(context.packageName,
            android.content.pm.PackageManager.GET_SIGNING_CERTIFICATES)
        val current = info.signingInfo?.apkContentsSigners?.singleOrNull() ?: return false
        return acceptsUpgrade(context.packageName, BuildConfig.DEBUG, sha256(current.toByteArray()),
            BuildConfig.SIGNER_SHA256, info.firstInstallTime, info.lastUpdateTime)
    }

    private fun previousOwner(): Account {
        val url = address() ?: throw IdentityError()
        val actor = JSONObject(read(LegacyKey.Actor) ?: throw RequestError(401))
        val pinned = pin(url) ?: throw IdentityError()
        val owner = Account(serverUrl(url), pinned, actor.text("user_id"), actor.text("username"), actor.text("role"), 0)
        if (!verified(owner)) throw IdentityError()
        return owner
    }

    private fun rules(owner: Account, store: MemoryStore): NetworkRules {
        val source = store.load("wifi:" + owner.scope) ?: read(LegacyKey.Routes)?.let(::JSONObject)
        return NetworkRules.read(source, owner.origin)
    }

    /** A pending device revoke survives logout and a change back to direct mode.
     * A grant or exchange requires the original verified account and Gateway route. */
    fun stageGateway(store: MemoryStore, portal: Portal) {
        if (!isSignedUpdate()) return
        val share = store.load(LEGACY_CHECKED) == null && runCatching {
            if (read(LegacyKey.Mode) != "authenticated") return@runCatching false
            val owner = previousOwner()
            owner.origin.originName() == SERVICE || rules(owner, store).gateway
        }.getOrDefault(false)
        portal.importVerifiedGrant(share) { read(LegacyKey.Gateway) }
    }

    /** The server authenticates the signature and revocation state. The locally
     * decoded claims below only reject inconsistent candidates before transmission. */
    fun upgrade(session: Session): Account {
        if (!isSignedUpdate() || session.store.load(LEGACY_CHECKED) != null ||
            read(LegacyKey.Mode) != "authenticated") throw RequestError(401)
        val owner = previousOwner()
        return session.upgrade(owner, rules(owner, session.store)) {
            val token = read(LegacyKey.Session) ?: throw RequestError(401)
            val sections = token.split('.')
            if (sections.size != 3) throw RequestError(401)
            val claims = JSONObject(String(Base64.getUrlDecoder().decode(sections[1]), Charsets.UTF_8))
            val version = try {
                validatedClaims(claims, owner, System.currentTimeMillis() / 1000L)
            } catch (_: Exception) {
                throw RequestError(401)
            }
            Account(owner.origin, owner.fingerprint, owner.userId, owner.username, owner.role, version) to
                Ticket(token, claims.getLong("exp"), true)
        }
    }

    /** Expo shared its document directory across sessions. Never silently
     * attach the contents to whoever signs in after an update. */
    internal fun oldUserDirectory(actor: Account): File? {
        if (!isSignedUpdate() || read(LegacyKey.Mode) != "authenticated" || !verified(actor)) return null
        val root = appPrivatePath(context.dataDir, "files", "user")
        return root.takeIf { it.parentFile == context.filesDir.canonicalFile && it.isDirectory }
    }

    private fun verified(actor: Account): Boolean {
        val original = address() ?: return false
        if (original != actor.origin.originName()) return false
        val identity = read(LegacyKey.Actor)?.let { JSONObject(it) } ?: return false
        return sameLegacyOwner(original, actor.userId, actor.fingerprint, identity, pin(original))
    }

    private fun Cursor.snapshot(): JSONObject {
        val row = JSONObject()
        for (index in 0 until columnCount) {
            val value = when (getType(index)) {
                Cursor.FIELD_TYPE_INTEGER -> getLong(index)
                Cursor.FIELD_TYPE_FLOAT -> getDouble(index)
                Cursor.FIELD_TYPE_STRING -> getString(index)
                Cursor.FIELD_TYPE_NULL -> JSONObject.NULL
                else -> throw ProtocolError()
            }
            row.put(getColumnName(index), value)
        }
        return row
    }

    private fun SQLiteDatabase.has(name: String): Boolean =
        rawQuery("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", arrayOf(name))
            .use { it.moveToFirst() }

    private fun restoreDrafts(actor: Account, store: MemoryStore, output: JSONArray) {
        val dbFile = context.legacyPreferences()
        if (!dbFile.isFile) return
        val archive = "archive:" + actor.scope
        dbFile.openLegacyDatabase().use { db ->
            if (!db.has("catalystLocalStorage") || !db.isReadOnly) return
            val origin = actor.origin.originName()
            val dots = "aoidots:resident:v1:" + origin + ":" + actor.userId
            val inputs = db.rawQuery(
                "SELECT key FROM catalystLocalStorage WHERE key GLOB ? OR key=?",
                arrayOf("aoitalk_chat_composer_draft_v1:*", dots),
            ).use { cursor -> buildList { while (cursor.moveToNext()) add(cursor.getString(0)) } }
            for (key in inputs) {
                val conversation = conversationFromDraftKey(key, origin, actor.userId)
                if (key != dots && conversation == null) continue
                val json = db.rawQuery("SELECT value FROM catalystLocalStorage WHERE key=?", arrayOf(key)).use {
                    if (it.moveToFirst()) runCatching { JSONObject(it.getString(0)) }.getOrNull() else null
                } ?: continue
                if (conversation != null) {
                    if (json.opt("version") != 1 || json.stringOrNull("text") == null ||
                        json.stringOrNull("revision") == null) continue
                    val slot = "draft:" + sha256(key.toByteArray())
                    store.store("$archive:$slot", json.put("session", conversation))
                    output.put(JSONObject().put("slot", slot).put("kind", "draft").put("title", "会話の下書き"))
                } else {
                    for (item in json.rows("outbox")) {
                        val id = item.stringOrNull("client_message_id") ?: continue
                        if (item.stringOrNull("content") == null) continue
                        val slot = "dots:" + sha256(id.toByteArray())
                        store.store("$archive:$slot", item.put("session", json.stringOrNull("sessionId")))
                        output.put(JSONObject().put("slot", slot).put("kind", "draft").put("title", "AoiDots の未送信メッセージ"))
                    }
                }
            }
        }
    }


    private suspend fun importAppearance(client: AuthenticatedClient) {
        if (client.readLocal("chat.appearance.v1") == null) {
            val settings = previousAppearance(read("aoitalk_chat_avatar_enabled"),
                read("aoitalk_chat_wave_background_enabled"),
                read(intentStorageKey(client.server, client.userId)))
            client.writeLocal("chat.appearance.v1", settings)
        }
        if (client.readLocal("chat.defaultCharacter") == null) {
            val slug = read("aoitalk_default_character_name")?.trim().orEmpty()
            if (slug.isNotEmpty() && slug.none(Char::isISOControl)) {
                client.writeLocal("chat.defaultCharacter", JSONObject().put("slug", slug))
            }
        }
    }

    internal fun verifiedSource(client: AuthenticatedClient): File {
        if (!isSignedUpdate() || !verified(client.account)) throw RequestError(403)
        val original = context.legacyDatabase()
        return original
    }

    private fun SQLiteDatabase.columns(table: String): Set<String> =
        rawQuery("PRAGMA table_info($table)", null).use { rows ->
            buildSet { while (rows.moveToNext()) add(rows.getString(1)) }
        }


    /** No server-origin version, membership, receipt or prior resolution is
     * compatible with a never-published local creation. Check all actors. */
    private fun SQLiteDatabase.hasRemoteEvidence(table: String, id: String): Boolean {
        for ((journal, column) in listOf("general_row_versions" to "row_id",
            "sync_v3_membership" to "entity_id", "sync_v3_conflicts" to "entity_id",
            "outbox_resolution_records" to "entity_id")) {
            if (!has(journal) || !columns(journal).containsAll(setOf("table_name", column))) return true
            if (rawQuery("SELECT 1 FROM $journal WHERE table_name=? AND $column=? LIMIT 1",
                arrayOf(table, id)).use { it.moveToFirst() }) return true
        }
        return false
    }

    private fun SQLiteDatabase.originalCreate(
        table: String, id: String, actor: String, project: String?,
    ): String? {
        if (table !in setOf("projects", "tasks") || !has(table) || hasRemoteEvidence(table, id)) return null
        val operation = rawQuery("SELECT * FROM outbox WHERE table_name=? AND entity_id=? LIMIT 2",
            arrayOf(table, id)).use { rows ->
            if (!rows.moveToFirst()) return null
            val found = rows.snapshot()
            if (rows.moveToNext()) return null
            found
        }
        if (!initialCreate(operation, actor, table, id)) return null
        val payload = runCatching { JSONObject(operation.text("payload")) }.getOrNull() ?: return null
        val original = rawQuery("SELECT * FROM $table WHERE id=?", arrayOf(id)).use { rows ->
            if (!rows.moveToFirst()) return null
            rows.snapshot()
        }
        val valid = if (table == "projects") privateProject(original, payload) else {
            project != null && privateTask(original, payload, project) &&
                originalCreate("projects", project, actor, null) != null
        }
        return operation.text("op_id").takeIf { valid }
    }

    internal fun privateDraft(client: AuthenticatedClient, sessionId: String): Boolean {
        val file = verifiedSource(client)
        if (!file.isFile) return false
        return file.openLegacyDatabase().use { db ->
            if (!db.isReadOnly || !db.has("conversation_sessions") ||
                db.hasRemoteEvidence("conversation_sessions", sessionId)) return@use false
            db.rawQuery("SELECT id,user_id,project_id,is_group_chat,session_metadata,deleted_at FROM conversation_sessions WHERE id=?",
                arrayOf(sessionId)).use { rows ->
                rows.moveToFirst() && privateSession(rows.snapshot(), client.userId, sessionId)
            }
        }
    }

    // Only routing metadata enters the archive. Local private candidates
    // are reverified against the originals before and after live authorization.
    private fun SQLiteDatabase.pointers(
        actor: String, operation: String? = null, visit: (LegacyTarget?) -> Unit,
    ) {
        if (!has("outbox")) return
        val available = columns("outbox")
        val scope = "auth:$actor"
        val required = setOf("op_id", "auth_scope", "table_name", "action", "entity_id",
            "payload", "last_error", "docs_scope_key", "blocked_reason")
        if (!available.containsAll(required)) {
            if (operation == null) {
                val where = if ("auth_scope" in available) " WHERE auth_scope=? OR auth_scope IS NULL" else ""
                val args = if (where.isEmpty()) null else arrayOf(scope)
                rawQuery("SELECT count(*) FROM outbox$where", args).use {
                    if (it.moveToFirst()) repeat(it.getInt(0)) { visit(null) }
                }
            }
            return
        }
        val membership = has("docs_scope_membership") && columns("docs_scope_membership").containsAll(
            setOf("auth_scope", "scope_key", "scope_id", "project_id", "table_name", "entity_key", "state", "access", "read_only"))
        val where = if (operation == null) "(auth_scope=? OR auth_scope IS NULL)" else "auth_scope=? AND op_id=?"
        val args = if (operation == null) arrayOf(scope) else arrayOf(scope, operation)
        rawQuery("""SELECT op_id,auth_scope,table_name,action,entity_id,docs_scope_key,blocked_reason,last_error,
                CASE WHEN json_valid(payload) THEN json_extract(payload,'$.parent_id') END AS parent_id,
                CASE WHEN json_valid(payload) THEN json_extract(payload,'$.project_id') END AS project_id,
                CASE WHEN json_valid(payload) THEN json_extract(payload,'$.docs_library_id') END AS docs_library_id
                FROM outbox WHERE $where ORDER BY op_id""", args).use { pointers ->
            while (pointers.moveToNext()) {
                val row = pointers.snapshot()
                val ref = legacyTarget(row, actor)
                val table = row.text("table_name")
                val entity = privateId(row.stringOrNull("entity_id"))
                val operationId = row.text("op_id")
                if (entity != null && row.opt("action") == "create" && table in setOf("projects", "tasks") &&
                    row.opt("auth_scope") == scope && originalCreate(table, entity, actor, ref?.project) == operationId) {
                    val parent = if (table == "projects") entity else ref?.project
                    visit(parent?.let { LegacyTarget(operationId, table, "create", entity, it, null, ref?.project, privateCreate = true) })
                } else if (ref?.library == null) visit(ref)
                else if (!membership) visit(null)
                else {
                    val key = ref.library + "|project:" + ref.project.orEmpty()
                    val granted = rawQuery("""SELECT * FROM docs_scope_membership WHERE auth_scope=?
                        AND scope_key=? AND table_name=? AND entity_key=? LIMIT 1""",
                        arrayOf(scope, key, ref.table, ref.target)).use {
                        it.moveToFirst() && ref.membershipMatches(it.snapshot(), actor)
                    }
                    visit(ref.takeIf { granted })
                }
            }
        }
    }

    suspend fun readArchivedEdit(client: AuthenticatedClient, op: String): JSONObject {
        val file = verifiedSource(client)
        fun SQLiteDatabase.resolve(): LegacyTarget {
            var match: LegacyTarget? = null
            pointers(client.userId, op) { match = it }
            return match ?: throw RequestError(403)
        }
        val before = file.openLegacyDatabase().use { it.resolve() }
        client.authorizeEdit(before)
        return file.openLegacyDatabase().use { db ->
            if (!db.isReadOnly || db.resolve() != before) throw RequestError(403)
            db.rawQuery("SELECT payload FROM outbox WHERE auth_scope=? AND op_id=? AND blocked_reason IS NULL",
                arrayOf("auth:" + client.userId, op)).use {
                if (!it.moveToFirst()) throw RequestError(403)
                JSONObject(it.getString(0))
            }
        }
    }

    suspend fun stageAfterLogin(client: AuthenticatedClient) {
        if (!isSignedUpdate() || !verified(client.account)) return
        val store = client.store
        try {
            importAppearance(client)
        } catch (cancelled: kotlinx.coroutines.CancellationException) {
            throw cancelled
        } catch (_: Exception) {
            // Optional preferences must not prevent recovery of user originals.
        }
        try {
            com.aoitalk.mobile.docs.importMediaSettings(context, client)
        } catch (failure: kotlinx.coroutines.CancellationException) {
            throw failure
        } catch (_: Exception) {
            // Media preferences are optional. Keep the default policy until the user selects one.
        }
        if (client.canRoute() && store.load("wifi:" + client.scope) == null &&
            (!usesHomeRoutes(client.account.origin) || store.load(client.account.homeSettingsKey()) == null)) {
            val imported = runCatching {
                read(LegacyKey.Routes)?.let { NetworkRules.read(JSONObject(it), client.account.origin) }
            }.getOrNull()
            if (imported != null) client.changeNetworkRules(imported)
        }
        if (client.role == "admin" && client.readSecret("power.lan") == null) {
            val previous = runCatching { read(LegacyKey.Power)?.let { JSONObject(it).optJSONObject("lan") } }.getOrNull()
            if (previous != null && previous.opt("serverFingerprint") == client.server) {
                val pair = JSONObject().put("serverFingerprint", client.server).put("protocol", 1)
                    .put("key", previous.text("key")).put("lan_url", previous.text("url"))
                if (runCatching { com.aoitalk.mobile.settings.powerRoute(pair, client.server) }.isSuccess) {
                    client.registerPower(pair)
                }
            }
        }
        val archive = "archive:" + client.scope
        if (store.load(archive)?.opt("schema") != ARCHIVE_SCHEMA) capture(client)
        val entries = store.load(archive)?.rows("items").orEmpty()
        for (item in entries) {
            val slot = item.text("slot")
            if (!slot.startsWith("draft:")) continue
            val record = store.load("$archive:$slot") ?: continue
            val applied = "legacy-restored:" + client.scope + ":" + slot
            if (record.has("restored") || record.stringOrNull("activeCommand") != null || store.load(applied) != null) continue
            val sessionId = record.text("session")
            val response = try {
                client.get("/api/conversations/" + segment(sessionId)).obj()
            } catch (failure: kotlinx.coroutines.CancellationException) {
                throw failure
            } catch (_: Exception) { continue }
            val session = response.optJSONObject("session") ?: response
            if (session.opt("id") != sessionId || session.opt("user_id") != client.userId) continue
            val key = "chat.draft.$sessionId"
            if (client.readLocal(key) == null) {
                client.writeLocal(key, JSONObject().put("account", client.scope).put("owner", client.userId)
                    .put("project", session.stringOrNull("project_id")).put("text", record.text("text")))
            }
            store.store(applied, JSONObject().put("done", true))
            store.store("$archive:$slot", record.put("restored", true))
        }
    }

    private suspend fun restorePending(source: File, client: AuthenticatedClient, output: JSONArray) {
        if (!isSignedUpdate() || !verified(client.account)) return
        val archive = "archive:" + client.scope
        val candidates = source.openLegacyDatabase().use { db ->
            if (!db.isReadOnly || !db.has("conversation_sessions") || !db.has("conversation_messages")) return
            db.rawQuery("""SELECT m.id, m.session_id, s.project_id, m.message_metadata
                FROM conversation_sessions s JOIN conversation_messages m ON s.id=m.session_id
                WHERE s.user_id=? AND s.deleted_at IS NULL AND m.deleted_at IS NULL
                AND COALESCE(json_extract(s.session_metadata,'$.local_only'),0)=0
                AND m.role='user' AND COALESCE(m.is_active_branch,1)=1
                AND json_valid(m.message_metadata)
                AND json_extract(m.message_metadata,'$.pending')=1
                AND json_extract(m.message_metadata,'$.local_only')=1 ORDER BY m.created_at,m.id""",
                arrayOf(client.userId)).use { rows ->
                buildList {
                    while (rows.moveToNext()) {
                        val row = rows.snapshot()
                        if (eligiblePending(JSONObject(row.text("message_metadata")), client.account)) {
                            add(Triple(row.text("id"), row.text("session_id"), row.stringOrNull("project_id")))
                        }
                    }
                }
            }
        }
        for ((key, messages) in candidates.groupBy { it.second to it.third }) {
            val (sessionId, projectId) = key
            val revision = client.store.permissionRevision.value
            try {
                client.checkLegacySession(sessionId, projectId)
            } catch (cancelled: kotlinx.coroutines.CancellationException) {
                throw cancelled
            } catch (_: Exception) {
                continue
            }
            source.openLegacyDatabase().use { db ->
                for ((id) in messages) {
                    if (revision != client.store.permissionRevision.value) break
                    val content = db.rawQuery("""SELECT content FROM conversation_messages
                        WHERE id=? AND session_id=? AND role='user' AND deleted_at IS NULL""",
                        arrayOf(id, sessionId)).use { if (it.moveToFirst()) it.getString(0) else null } ?: continue
                    val slot = "pending:" + sha256(id.toByteArray())
                    val data = JSONObject().put("session", sessionId).put("project", projectId).put("content", content)
                    client.store.store("$archive:$slot", data)
                    output.put(JSONObject().put("slot", slot).put("kind", "pending")
                        .put("title", "サーバー会話の未送信入力"))
                }
            }
        }
    }

    /** Keep the original, its WAL, attachments, ownerless edits and sync receipts untouched.
     * Restored rows live in a separate archive. They never enter the new delivery queue. */
    suspend fun capture(client: AuthenticatedClient): LegacySummary {
        var stage = "保存場所"
        return try {
            captureVerified(client) { stage = it }
        } catch (cancel: kotlinx.coroutines.CancellationException) {
            throw cancel
        } catch (failure: RequestError) {
            throw failure
        } catch (failure: Exception) {
            // Never put raw storage paths, record contents or credentials on screen.
            throw LegacyCaptureFailure(stage, failure)
        }
    }

    private suspend fun captureVerified(client: AuthenticatedClient, stage: (String) -> Unit): LegacySummary {
        val actor = client.account
        val store = client.store
        val original = context.legacyDatabase()
        if (!original.exists() && !context.legacyPreferences().exists()) {
            return LegacySummary("旧版の端末データはありません。")
        }
        stage("署名と接続先")
        if (!isSignedUpdate() || !verified(actor)) return LegacySummary("旧版の接続先・署名・アカウントが一致せず、原本を保持しています。")
        val output = JSONArray()
        val prefix = "archive:" + actor.scope
        stage("現在のアカウント")
        client.requireLegacyActor()
        val grant = client.permissionRevision.value
        var unowned = 0L
        val previous = store.load(prefix)?.rows("items").orEmpty().associateBy { it.text("slot") }
        stage("旧版の下書き")
        restoreDrafts(actor, store, output)
        stage("旧版のデータベース")
        if (original.exists()) original.openLegacyDatabase().use { db ->
            check(db.isReadOnly)
            // The previous app is not running during an upgrade. Keep the database read-only.
            db.rawQuery("PRAGMA quick_check(1)", null).use {
                check(it.moveToFirst() && it.getString(0) == "ok")
            }
            stage("未送信の変更")
            db.pointers(actor.userId) { ref ->
                if (ref == null) unowned++ else {
                    val slot = "outbox:" + sha256(ref.operation.toByteArray())
                    output.put(JSONObject().put("slot", slot).put("kind", "edit")
                        .put("operation", ref.operation)
                        .put("private_create", ref.table.takeIf { ref.privateCreate }))
                }
            }
            stage("端末内の会話")
            if (db.has("conversation_sessions") && db.has("conversation_messages")) {
                db.rawQuery("""SELECT * FROM conversation_sessions
                    WHERE user_id=? AND deleted_at IS NULL AND project_id IS NULL
                    AND json_valid(session_metadata)=1
                    AND json_extract(session_metadata,'$.local_only')=1 ORDER BY updated_at DESC""",
                    arrayOf(actor.userId)).use { sessions ->
                    while (sessions.moveToNext()) {
                        val row = sessions.snapshot()
                        val id = row.text("id")
                        val slot = "conversation:" + sha256(id.toByteArray())
                        val messages = JSONArray()
                        db.rawQuery("""SELECT * FROM conversation_messages WHERE session_id=?
                            AND deleted_at IS NULL ORDER BY created_at,id""", arrayOf(id)).use { lines ->
                            while (lines.moveToNext()) {
                                val line = lines.snapshot()
                                val hash = sha256(line.text("id").toByteArray())
                                store.store("$prefix:$slot:$hash", line)
                                messages.put(hash)
                            }
                        }
                        store.store("$prefix:$slot", row.put("lines", messages))
                        output.put(JSONObject().put("slot", slot).put("kind", "conversation"))
                    }
                }
            }
        }
        stage("送信待ちの会話")
        if (original.exists()) restorePending(original, client, output)
        stage("照合結果の保管")
        for (row in output.objects()) {
            val slot = row.text("slot")
            if (previous.containsKey(slot) && slot.startsWith("draft:")) {
                val draft = store.load("$prefix:$slot")
                if (draft != null) store.store("$prefix:$slot", draft.put("restored", true))
            }
        }
        store.transaction { db ->
            if (client.permissionRevision.value != grant) throw RequestError(403)
            db.delete("objects", "slot GLOB ?", arrayOf("$prefix:outbox:*"))
            store.store(prefix, JSONObject().put("schema", ARCHIVE_SCHEMA).put("items", output).put("unknown", unowned))
        }
        return LegacySummary("旧版の記録を読み取り専用で保管しました。", output.objects(), unowned)
    }
}

internal class LegacyCaptureFailure(val stage: String, cause: Exception) : Exception(stage, cause)

internal data class LegacySummary(val message: String, val items: List<JSONObject> = emptyList(), val unknown: Long = 0)
