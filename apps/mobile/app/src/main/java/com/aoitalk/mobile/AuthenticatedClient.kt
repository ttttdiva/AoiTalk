package com.aoitalk.mobile

import android.content.ContentResolver
import android.content.Context
import android.net.Uri
import android.provider.OpenableColumns
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.channels.awaitClose
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.delay
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.flow.*
import kotlinx.coroutines.runInterruptible
import kotlinx.coroutines.suspendCancellableCoroutine
import kotlinx.coroutines.withContext
import kotlinx.coroutines.sync.withLock
import okhttp3.*
import okhttp3.MediaType.Companion.toMediaTypeOrNull
import okhttp3.RequestBody.Companion.toRequestBody
import okio.BufferedSink
import org.json.JSONObject
import java.io.IOException
import java.util.concurrent.ConcurrentHashMap
import kotlin.coroutines.resume
import kotlin.coroutines.resumeWithException

internal fun socketDenial(code: Int): RequestError? = when (code) {
    1008, 4403 -> RequestError(403)
    4401 -> RequestError(401)
    else -> null
}

/** Keep binary POSTs confined to the two authenticated character audition routes. */
internal fun voicePreviewLimit(path: String): Int {
    val match = Regex("/api/characters/manage/[A-Za-z0-9_-]+/voice-assets/(drama3/)?preview")
        .matchEntire(path) ?: throw IllegalArgumentException("許可されていない試聴先です。")
    return (if (match.groups[1] == null) 16 else 64) * 1024 * 1024
}

/** Owner-only document data is refused if the server session belongs to another account. */
internal fun Request.Builder.personalOwner(path: String, userId: String): Request.Builder =
    if (path.startsWith("/api/personal-documents/")) header("X-AoiTalk-Personal-Owner", userId) else this

internal fun cacheAllowed(path: String): Boolean {
    val section = path.removePrefix("/api/").substringBefore("/")
    return when (section) {
        "tasks", "projects" -> path.substringAfterLast('/') !in setOf(
            "agent-runs", "work-items", "conversation", "attempts", "transcript", "artifacts",
        ) && !path.contains("/operations/")
        "spaces", "project-board", "explorer", "task-occurrences", "conversation-agents", "memories" -> true
        "conversations" -> !path.contains("/agent-runs") && !path.contains("/work-items") &&
            !path.contains("/character-engine")
        "aoidots" -> path == "/api/aoidots/thread"
        "docs" -> !path.contains("/supertag-apps") && !path.contains("/contact-media") &&
            !path.contains("/event-monitor-roster")
        "apps" -> !path.contains("/logs") && !path.contains("/files")
        else -> false
    }
}

/** Only these answers are about access; every other failure leaves the local copy alone. */
internal fun deniesAccess(error: RequestError): Boolean = error.status == 401 || error.status == 403

/** The local row that a 404 on [path] is about; null when the path names something inside it. */
internal fun missingRow(path: String): Pair<String, String>? {
    val match = Regex("/api/(tasks|projects|docs/nodes)/([0-9a-fA-F-]{36})").matchEntire(path) ?: return null
    val table = if (match.groupValues[1] == "docs/nodes") "knowledge_nodes" else match.groupValues[1]
    return table to match.groupValues[2]
}

internal class AuthenticatedClient(
    private val context: Context,
    private val session: Session,
    internal val account: Account,
    private val expired: () -> Unit,
    private val rejected: () -> Unit,
) : MobileClient {
    init { session.onExpired = expired }
    internal fun remainingMillis() = session.remainingMillis()
    internal fun requireOffline() = session.requireOffline()
    internal val store = session.store
    // Activity recreation keeps this session. Permission changes must discard its work history.
    private var overview: Pair<Long, com.aoitalk.mobile.work.OverviewCache>? = null
    internal fun workOverview(permission: Long): com.aoitalk.mobile.work.OverviewCache =
        overview?.takeIf { it.first == permission }?.second
            ?: com.aoitalk.mobile.work.OverviewCache().also { overview = permission to it }
    internal val portal get() = session.portal
    /**
     * OkHttp cancel closes the TLS socket synchronously (close_notify write).
     * Callers run on the main thread (viewModelScope, lifecycle, network
     * callbacks), where that write throws NetworkOnMainThreadException and
     * crashes the app whenever a socket fails, e.g. a 502 while the backend
     * restarts. Always close sockets and calls on OkHttp's own executor.
     */
    private fun cancelOffMain(action: () -> Unit) {
        runCatching { session.http.dispatcher.executorService.execute { runCatching(action) } }
    }

    private fun cancelSockets() {
        val open = sockets.values.toList()
        sockets.clear()
        hasScreenSocket.value = false
        if (open.isNotEmpty()) cancelOffMain { open.forEach { it.cancel() } }
    }

    internal fun hold(value: Boolean) {
        session.hold(value)
        if (value) {
            cancelSockets()
            connected.value = false
        }
    }
    internal suspend fun registerPower(pairing: JSONObject) = withContext(Dispatchers.IO) {
        session.requireLive()
        require(pairing.text("serverFingerprint") == server && role == "admin")
        store.transaction {
            store.store("secret:" + recordId("power.lan"), JSONObject().put("value", pairing.toString()))
            store.store("power-login:" + sha256(server.toByteArray()), pairing)
        }
    }
    override suspend fun clearHttpCache() = withContext(Dispatchers.IO) { store.clearResponses(scope) }
    internal val sync by lazy { SyncEngine(this) }
    internal val files by lazy { FileOutbox(this) }
    override val scope = account.scope
    override val userId = account.userId
    override val username = account.username
    override val role = account.role
    override val server = account.origin.originName()
    private val connected = MutableStateFlow(true)
    private val project = MutableStateFlow<String?>(null)
    private val space = MutableStateFlow<String?>(null)
    private val pending = MutableStateFlow(false)
    private val updates = MutableSharedFlow<JSONObject>(extraBufferCapacity = 32)
    private val projectGuard = kotlinx.coroutines.sync.Mutex()
    private val sockets = ConcurrentHashMap<String, WebSocket>()
    internal val hasScreenSocket = MutableStateFlow(false)
    override val online = connected.asStateFlow()
    override val permissionRevision = store.permissionRevision.asStateFlow()
    override val events = updates.asSharedFlow()
    override val projectId = project.asStateFlow()
    override val spaceId = space.asStateFlow()
    override val dotsPending = pending.asStateFlow()
    override fun setDotsPending(pending: Boolean) { this.pending.value = pending }

    fun retire() {
        session.retire()
        cancelSockets()
    }

    internal fun networkAvailable(available: Boolean) {
        session.invalidateNetwork()
        cancelSockets()
        connected.value = available
    }

    internal fun canRoute() = session.canRoute()
    internal fun currentRoute() = session.currentRoute()
    internal suspend fun rules() = withContext(Dispatchers.IO) { session.routing() }
    internal suspend fun changeNetworkRules(value: NetworkRules) = withContext(Dispatchers.IO) {
        session.configure(value)
        cancelSockets()
    }

    private suspend fun <T> authorized(block: suspend () -> T): T = withContext(Dispatchers.IO) {
        session.requireLive()
        try {
            val result = block()
            session.requireLive()
            connected.value = true
            result
        } catch (e: RequestError) {
            session.requireLive()
            if (deniesAccess(e)) store.invalidate(scope)
            if (e.status == 401) rejected()
            throw e
        } catch (e: IOException) {
            session.requireLive()
            currentCoroutineContext().ensureActive()
            try {
                session.requireOffline()
            } catch (_: RequestError) {
                expired()
                throw CancellationException("session renewal required")
            }
            connected.value = false
            throw e
        }
    }

    private suspend fun <T> execute(request: Request, timeout: Long? = null, consume: (Response) -> T): T =
        suspendCancellableCoroutine { continuation ->
            val http = if (timeout == null) session.http else session.http.newBuilder()
                .readTimeout(timeout, java.util.concurrent.TimeUnit.SECONDS)
                .writeTimeout(timeout, java.util.concurrent.TimeUnit.SECONDS)
                .callTimeout(timeout, java.util.concurrent.TimeUnit.SECONDS)
                .build()
            val call = http.newCall(request)
            continuation.invokeOnCancellation { cancelOffMain { call.cancel() } }
            session.requireLive()
            call.enqueue(object : Callback {
                override fun onFailure(call: Call, e: IOException) = continuation.resumeWithException(e)
                override fun onResponse(call: Call, response: Response) {
                    val result = runCatching {
                        response.use {
                            session.requireLive()
                            consume(it)
                        }
                    }
                    continuation.resumeWith(result)
                }
            })
        }

    private fun recordId(key: String): String {
        require(key.isNotBlank())
        return "local:$scope:" + sha256(key.toByteArray())
    }

    override suspend fun readLocal(key: String): JSONObject? = withContext(Dispatchers.IO) {
        session.requireLive()
        store.load(recordId(key))
    }

    override suspend fun writeLocal(key: String, value: JSONObject?) = withContext(Dispatchers.IO) {
        session.requireLive()
        store.store(recordId(key), value)
    }

    override suspend fun readSecret(name: String): String? = withContext(Dispatchers.IO) {
        session.requireLive()
        store.load("secret:" + recordId(name))?.text("value")
    }

    override suspend fun writeSecret(name: String, value: String?) = withContext(Dispatchers.IO) {
        session.requireLive()
        store.store("secret:" + recordId(name), value?.let { JSONObject().put("value", it) })
    }

    suspend fun restoreSelection() {
        val previous = readLocal("project.selection") ?: return
        project.value = previous.stringOrNull("id")
        space.value = previous.stringOrNull("space")
    }

    override suspend fun selectProject(id: String?, spaceId: String?) {
        writeLocal("project.selection", JSONObject().put("id", id).put("space", spaceId))
        project.value = id
        space.value = spaceId
    }

    override suspend fun localTasks(): List<JSONObject> = localRows("tasks")

    // Unlike localRows, list filters must run before any limit. Keep the
    // authorization marker and all membership rows in one completed sync view.
    internal suspend fun offlineTaskList(
        filter: Map<String, String>, search: String, detailId: String? = null,
    ): List<JSONObject>? =
        withContext(Dispatchers.IO) {
            session.requireLive()
            session.requireOffline()
            val generation = permissionRevision.value
            val job = currentCoroutineContext()
            val result = store.transaction { db ->
                if (!sync.ready("tasks")) return@transaction null
                fun visit(kind: String, accept: (String, JSONObject) -> Unit) {
                    val exact = detailId?.takeIf { kind == "tasks" }
                    val clause = if (exact != null) " AND entity=?" else ""
                    val args = if (exact != null) arrayOf(scope, kind, exact) else arrayOf(scope, kind)
                    db.rawQuery("""SELECT entity,membership,payload FROM snapshots
                        WHERE scope=? AND kind=?$clause ORDER BY updated DESC,entity,membership""",
                        args).use { cursor ->
                        val seen = mutableSetOf<String>()
                        while (cursor.moveToNext()) {
                            job.ensureActive()
                            val id = cursor.getString(0)
                            if (!seen.add(id)) continue
                            val slot = "row:$scope:$kind:$id:" + cursor.getString(1)
                            val bytes = cursor.getBlob(2)
                            val row = if (bytes.isNotEmpty()) store.open(slot, bytes)
                                else store.load(slot) ?: throw ProtocolError()
                            if (row.stringOrNull("id")?.let { it != id } == true) throw ProtocolError()
                            if (row.isNull("deleted_at") && row.isNull("archived_at")) accept(id, row)
                        }
                    }
                }
                val projects = mutableMapOf<String, Pair<String?, String?>>()
                visit("projects") { id, row -> projects[id] = row.stringOrNull("space_id") to row.stringOrNull("name") }
                val visible = mutableListOf<JSONObject>()
                visit("tasks") { id, row ->
                    val project = row.stringOrNull("project_id")?.let { projects[it] }
                    offlineTaskSummary(id, row, project, filter, search)?.let { entry ->
                        if (detailId != null) {
                            if (detailId != id) throw ProtocolError()
                            entry.put("description", row.stringOrNull("description"))
                        }
                        visible.add(entry)
                    }
                }
                visible
            }
            session.requireLive()
            session.requireOffline()
            if (permissionRevision.value != generation) null else result
        }

    override suspend fun localRows(table: String, limit: Int): List<JSONObject> = withContext(Dispatchers.IO) {
        session.requireLive()
        store.transaction {
            // A running pull replaces rows page by page and keeps the previous ones until then.
            if (!sync.ready(table)) emptyList()
            else store.records(scope, table, limit)
        }
    }

    override suspend fun queueEdit(table: String, action: String, entityId: String, patch: JSONObject,
                                   baseUpdatedAt: String?): String {
        session.requireLive()
        return sync.queue(table, action, entityId, patch, baseUpdatedAt)
    }

    override suspend fun flushEdits() {
        session.requireLive()
        sync.sync(pull = false)
    }

    internal suspend fun reconcileProjects(ids: Set<String>) = projectGuard.withLock {
        val previous = readLocal("projects.visible")?.optJSONArray("ids")
        val revoked = previous?.let { items ->
            List(items.length(), items::getString).filterNot { it in ids }
        }.orEmpty()
        val lost = project.value?.takeIf { it !in ids }
        if (revoked.isNotEmpty() || lost != null) {
            store.invalidate(scope)
            if (lost != null) selectProject(null, null)
            val changed = org.json.JSONArray((revoked + listOfNotNull(lost)).distinct())
            updates.tryEmit(JSONObject().put("type", "projects.revoked").put("ids", changed))
        }
        writeLocal("projects.visible", JSONObject().put("ids", org.json.JSONArray(ids)))
    }

    internal suspend fun get(
        path: String,
        query: Map<String, String> = emptyMap(),
        timeoutSeconds: Long,
    ): JsonReply = authorized {
        execute(session.request(path, query).personalOwner(path, userId).build(), timeoutSeconds) { it.jsonReply() }
    }

    private fun responseGeneration(path: String): String {
        val access = store.accessGeneration(scope)
        if (path != "/api/task-occurrences") return access
        val revision = store.load("calendar-revision:$scope")?.text("id") ?: return access
        return "$access:calendar:$revision"
    }

    override suspend fun cachedGet(path: String, query: Map<String, String>): JsonReply? = withContext(Dispatchers.IO) {
        session.requireLive()
        if (!cacheAllowed(path)) return@withContext null
        val url = session.base.resource(path, query.toSortedMap())
        val generation = responseGeneration(path)
        val key = "http:$scope:$generation:" + sha256(url.toString().toByteArray())
        val previous = store.load(key) ?: return@withContext null
        if (responseGeneration(path) != generation) return@withContext null
        JsonReply(previous.get("value"), offline = true)
    }

    override suspend fun get(path: String, query: Map<String, String>, cache: Boolean): JsonReply {
        val url = session.base.resource(path, query.toSortedMap())
        val generation = if (cache && cacheAllowed(path)) withContext(Dispatchers.IO) {
            responseGeneration(path)
        } else null
        val key = if (generation != null) "http:$scope:$generation:" + sha256(url.toString().toByteArray()) else null
        return try {
            authorized {
                val response = execute(session.request(path, query).personalOwner(path, userId).build()) { it.jsonReply() }
                val catalog = path == "/api/projects" && query.isEmpty()
                if (catalog) {
                    val visible = permittedProjects(response.rows("projects"), userId, role)
                    reconcileProjects(visible.map { it.text("id") }.toSet())
                    response.obj().put("projects", org.json.JSONArray(visible)).put("total", visible.size)
                }
                if (key != null) {
                    if (responseGeneration(path) != generation) {
                        if (catalog) return@authorized response
                        throw RequestError(409)
                    }
                    val saved = JSONObject().put("value", response.value)
                    store.store(key, saved.takeIf { it.toString().length <= 1024 * 1024 })
                }
                response
            }
        } catch (e: IOException) {
            session.requireLive()
            val previous = key?.let { withContext(Dispatchers.IO) {
                if (responseGeneration(path) == generation) store.load(it) else null
            } } ?: throw e
            JsonReply(previous.get("value"), offline = true)
        } catch (e: RequestError) {
            // One missing entity must not cost the whole local copy: a deleted conversation or a
            // mistyped folder also answers 404. Lost access shows in the project list instead.
            if (e.status == 404 && key != null) withContext(Dispatchers.IO) {
                store.store(key, null)
                missingRow(path)?.let { (table, id) -> sync.forget(table, id) }
            }
            throw e
        }
    }

    override suspend fun send(
        method: String, path: String, body: JSONObject?, query: Map<String, String>, expectedUpdatedAt: String?,
        idempotencyKey: String?,
    ): JsonReply = authorized {
        require(method in setOf("POST", "PATCH", "PUT", "DELETE"))
        val request = session.request(path, query).personalOwner(path, userId)
        if (path == "/api/memories" && method == "POST" && body?.opt("create_only") == true) {
            request.header("X-AoiTalk-Memory-Owner", userId)
        }
        if (idempotencyKey != null) request.header("Idempotency-Key", idempotencyKey)
        if (expectedUpdatedAt != null) request.header("X-AoiTalk-Expected-Updated-At", expectedUpdatedAt)
        val content = if (method == "DELETE" && body == null) null
            else (body?.toString() ?: "").toRequestBody(if (body != null) jsonMedia else null)
        val timeout = when {
            method != "POST" -> null
            Regex("/api/conversations/[^/]+/character-engine/[^/]+/analysis").matches(path) -> 200L
            // The answer arrives after a character, or the summary model, has finished.
            Regex("/api/conversations/[^/]+/(next-turn|compress|reply-suggestions)").matches(path) -> 420L
            // The first voice waits until the server has read the voice model.
            path == "/api/mobile-voice/speech" -> 670L
            // The answer arrives after the Drive download and page reading finish.
            Regex("/api/personal-documents/drive/receipts/[^/]+/(retry|trash)").matches(path) -> 600L
            else -> null
        }
        val response = execute(request.method(method, content).build(), timeout) { it.jsonReply() }
        if (method == "POST" && path.startsWith("/api/task-occurrences/") && path.endsWith("/cancel")) {
            val ids = cancellationIds(response.obj(), body ?: throw ProtocolError(), path.split('/')[3])
            sync.acknowledgeCancellation(ids)
        } else if (path.startsWith("/api/task-occurrences/") ||
            (path.startsWith("/api/tasks/") && path.endsWith("/recurrence"))) {
            com.aoitalk.mobile.notifications.DeviceReminders.invalidateTask(
                context, store, scope, path.split('/')[3],
            )
        }
        return@authorized response
    }

    override suspend fun upload(
        path: String, uri: Uri, field: String, fields: Map<String, String>, query: Map<String, String>,
    ): JsonReply = authorized {
        require(uri.scheme == ContentResolver.SCHEME_CONTENT)
        val resolver = context.contentResolver
        var size: Long? = null
        val columns = arrayOf(OpenableColumns.DISPLAY_NAME, OpenableColumns.SIZE)
        val filename = resolver.query(uri, columns, null, null, null)?.use {
            if (!it.moveToFirst()) return@use null
            val index = it.getColumnIndex(OpenableColumns.SIZE)
            if (index >= 0 && !it.isNull(index)) size = it.getLong(index).takeIf { n -> n > 0L }
            it.getColumnIndex(OpenableColumns.DISPLAY_NAME).takeIf { i -> i >= 0 }?.let(it::getString)
        }?.substringAfterLast('/')?.substringAfterLast('\\')?.filterNot { it.isISOControl() }
            ?.take(255)?.takeIf { it.isNotBlank() } ?: "upload"
        val mediaType = resolver.getType(uri)?.toMediaTypeOrNull()
        val upload = FileUpload(session::request, { request ->
            execute(request, 3600L) { if (request.method == "PUT") it.uploadReply() else it.jsonReply() }
        }, session::requireTransport)
        fun open() = resolver.openInputStream(uri) ?: throw IOException("file unavailable")
        suspend fun send(source: UploadSource) = source.use {
            upload.send(path, query, fields, field, filename, mediaType, it)
        }
        size?.let { return@authorized send(UploadSource(it, ::open)) }
        // Pipe-backed providers may omit SIZE. Measure once, without retaining the file in memory.
        val copy = java.io.File.createTempFile("upload-", null, context.cacheDir)
        try {
            open().use { input ->
                copy.outputStream().use { output ->
                    val buffer = ByteArray(64 * 1024)
                    while (true) {
                        currentCoroutineContext().ensureActive()
                        session.requireTransport()
                        val count = input.read(buffer)
                        if (count < 0) break
                        output.write(buffer, 0, count)
                    }
                }
            }
            send(UploadSource(copy.length(), copy::inputStream))
        } finally {
            copy.delete()
        }
    }

    /** Empty multipart upload has an explicit no-replace guarantee. The text
     * edit endpoint can overwrite an existing file and cannot be used here. */
    internal suspend fun createBlankFile(project: String?, path: String, name: String) = authorized {
        require(fileEntryName(name) == name)
        val part = ByteArray(0).toRequestBody("text/plain".toMediaTypeOrNull())
        val body = MultipartBody.Builder().setType(MultipartBody.FORM).addFormDataPart("file", name, part).build()
        val request = session.request(fileEndpoint(project) + "/upload", mapOf("path" to path, "overwrite" to "false"))
        val result = execute(request.post(body).build()) { it.jsonReply() }
        if (result.obj().opt("success") != true) throw ProtocolError()
    }

    override fun mediaGeneration(): String {
        session.requireLive()
        return store.accessGeneration(scope)
    }

    override fun sealMedia(slot: String, bytes: ByteArray): ByteArray {
        session.requireLive()
        return store.seal("media:$scope:$slot", bytes)
    }

    override fun openMedia(slot: String, bytes: ByteArray): ByteArray {
        session.requireLive()
        return store.openBytes("media:$scope:$slot", bytes)
    }

    override suspend fun streamMedia(path: String, query: Map<String, String>, consume: (java.io.InputStream) -> Unit) {
        val attachment = path == "/api/explorer/download" || path == "/api/explorer/image-thumbnail"
        require(path.startsWith("/api/docs/") || attachment)
        authorized {
            val request = session.request(path, query).header("Accept", "*/*").build()
            execute(request, if (attachment) 3600L else null) { response ->
                if (!response.isSuccessful) response.jsonReply()
                val body = response.body ?: throw ProtocolError()
                body.byteStream().use(consume)
            }
        }
    }

    private fun Response.boundedBytes(maxBytes: Int): ByteArray {
        if (!isSuccessful) jsonReply()
        val source = body?.source() ?: throw ProtocolError()
        if (source.request(maxBytes.toLong() + 1)) throw ProtocolError()
        return source.readByteArray()
    }

    override suspend fun postMediaBytes(path: String, body: JSONObject, maxBytes: Int): ByteArray = authorized {
        require(maxBytes in 1..voicePreviewLimit(path))
        val content = body.toString().toByteArray()
        val request = session.request(path).header("Accept", "audio/wav")
            .post(object : RequestBody() {
                override fun isOneShot() = true
                override fun contentType() = jsonMedia
                override fun contentLength() = content.size.toLong()
                override fun writeTo(sink: BufferedSink) { sink.write(content) }
            }).build()
        execute(request, 905L) { it.boundedBytes(maxBytes) }
    }

    override suspend fun mediaBytes(path: String, maxBytes: Int, query: Map<String, String>): ByteArray = authorized {
        require(maxBytes in 1..(64 * 1024 * 1024))
        val request = session.request(path, query).header("Accept", "*/*").build()
        execute(request) { it.boundedBytes(maxBytes) }
    }

    /** The whole original for an in-app image view. Larger files never finish downloading. */
    internal suspend fun viewBytes(path: String, query: Map<String, String>, limit: Int): ByteArray = authorized {
        require(limit in 1..(64 * 1024 * 1024))
        val request = session.request(path, query).header("Accept", "*/*").build()
        execute(request, 900L) { response ->
            if (!response.isSuccessful) response.jsonReply()
            val body = response.body ?: throw ProtocolError()
            if (body.contentLength() > limit) throw MediaTooLarge()
            val source = body.source()
            if (source.request(limit.toLong() + 1)) throw MediaTooLarge()
            source.readByteArray()
        }
    }

    /** One byte range for the in-app video player. Only these bytes cross the network. */
    internal suspend fun viewRange(
        path: String, query: Map<String, String>, start: Long, endInclusive: Long, version: String?,
    ): RangeChunk = authorized {
        require(start >= 0 && endInclusive >= start && endInclusive - start < 32L * 1024 * 1024)
        val request = session.request(path, query).header("Accept", "*/*").header("Accept-Encoding", "identity")
            .header("Range", "bytes=$start-$endInclusive")
        if (version != null) request.header("If-Range", version)
        execute(request.build(), 300L) { readRangeResponse(it, start, endInclusive, version) }
    }

    override suspend fun download(path: String, uri: Uri, query: Map<String, String>) {
        require(uri.scheme == ContentResolver.SCHEME_CONTENT)
        authorized {
            val transfer = FileDownload()
            var output: java.io.OutputStream? = null
            try {
                do {
                    currentCoroutineContext().ensureActive()
                    val request = transfer.request(session.request(path, query))
                    val done = execute(request, 3600L) { response ->
                        if (!response.isSuccessful) response.jsonReply()
                        transfer.receive(response) { buffer, size ->
                            session.requireTransport()
                            val stream = output ?: context.contentResolver.openOutputStream(uri, "wt")
                                ?.also { output = it } ?: throw IOException()
                            stream.write(buffer, 0, size)
                        }
                    }
                } while (!done)
            } finally {
                output?.close()
            }
        }
    }

    // Yield the receive-only connection as soon as the UI has a socket. It must
    // never occupy the session slot used to send events from an open room.
    internal fun receiveEvents(sessionId: String) = socket(sessionId, receiveOnly = true)

    private fun socket(sessionId: String, receiveOnly: Boolean = false): Flow<JSONObject> = callbackFlow {
        val request = runInterruptible(Dispatchers.IO) {
            session.request("/ws", mapOf("session_id" to sessionId)).build()
        }
        val http = session.http.newBuilder().pingInterval(30, java.util.concurrent.TimeUnit.SECONDS).build()
        val peer = http.newWebSocket(request, object : WebSocketListener() {
            override fun onOpen(webSocket: WebSocket, response: Response) {
                if (!receiveOnly && sockets.putIfAbsent(sessionId, webSocket) != null) {
                    cancelOffMain { webSocket.cancel() }
                    close(IllegalStateException("duplicate session"))
                    return
                }
                if (!receiveOnly) hasScreenSocket.value = true
                connected.value = true
                trySend(JSONObject().put("type", "socket_connected").put("session_id", sessionId))
            }

            override fun onMessage(webSocket: WebSocket, text: String) {
                val value = runCatching { JSONObject(text) }.getOrNull() ?: return
                val id = value.optJSONObject("data")?.stringOrNull("session_id") ?: value.stringOrNull("session_id")
                if (id != null && id != sessionId) return
                updates.tryEmit(value)
                if (!trySend(value).isSuccess) close(IOException("stream backlog"))
            }

            override fun onClosing(webSocket: WebSocket, code: Int, reason: String) {
                trySend(JSONObject().put("type", "socket_disconnected").put("session_id", sessionId)
                    .put("close_code", code))
                webSocket.close(1000, null)
                close(socketDenial(code))
            }

            override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
                trySend(JSONObject().put("type", "socket_disconnected").put("session_id", sessionId)
                    .put("http_status", response?.code).put("failure", failureCategory(t)))
                when {
                    response?.header("X-AZV-Gateway-Error")?.equals("invalid_token", true) == true -> close(GatewayError())
                    response?.code == 401 -> close(RequestError(401))
                    response?.code == 403 -> close(RequestError(403))
                    else -> close(IOException("connection interrupted"))
                }
            }
        })
        awaitClose {
            if (sockets.remove(sessionId, peer)) hasScreenSocket.value = sockets.isNotEmpty()
            // awaitClose runs in the collector's context (main thread), so
            // cancelling here directly crashed on every socket failure.
            cancelOffMain { peer.cancel() }
        }
    }

    override fun sessionEvents(sessionId: String): Flow<JSONObject> = flow {
        require(sessionId.isNotBlank())
        while (true) {
            session.requireLive()
            try {
                emitAll(socket(sessionId))
            } catch (e: RequestError) {
                // While the server restarts, the gateway in front of it answers 502. That says
                // nothing about access, so the local copy stays and the socket opens again later.
                if (deniesAccess(e)) withContext(Dispatchers.IO) { store.invalidate(scope) }
                if (!isTransient(e)) throw e
                currentCoroutineContext().ensureActive()
            } catch (_: IOException) {
                currentCoroutineContext().ensureActive()
            }
            delay(5000)
        }
    }

    override fun sendEvent(sessionId: String, payload: JSONObject): Boolean {
        val target = payload.optJSONObject("data")?.stringOrNull("session_id") ?: return false
        return target == sessionId && sockets[sessionId]?.send(payload.toString()) == true
    }

    fun forgetSession(reconnect: Boolean = false): Boolean = session.forget(reconnect)

    suspend fun logout() = withContext(Dispatchers.IO) { session.revokeRetired() }
}
