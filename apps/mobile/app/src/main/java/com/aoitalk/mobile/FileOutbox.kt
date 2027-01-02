package com.aoitalk.mobile

import androidx.compose.foundation.ExperimentalFoundationApi
import androidx.compose.foundation.ScrollState
import androidx.compose.foundation.text.input.TextFieldState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateMapOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.text.TextRange
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import org.json.JSONArray
import org.json.JSONObject

/** The text the server last confirmed, and the byte digest every later write has to name. */
internal class FileBase(val content: String, val etag: String?)

/** Why an edit is still only on this device. A save that simply works never produces one. */
internal sealed interface FileHold {
    data object Offline : FileHold
    data object Conflict : FileHold
    data class Refused(val message: String) : FileHold
}

internal class HeldFile(val project: String?, val path: String, val reason: FileHold)

internal fun fileHold(failure: Exception): FileHold = when {
    failure is RequestError && failure.status in setOf(409, 412) -> FileHold.Conflict
    isTransient(failure) || failure is java.io.IOException -> FileHold.Offline
    else -> FileHold.Refused((failure as? RequestError)?.takeIf { it.status in setOf(400, 422) }?.detail ?: failureMessage(failure))
}

/** One open text file. It belongs to the signed-in session, so a tab switch or a rotation
 * keeps the text, the cursor and the undo history. Nothing enters an Activity Bundle. */
internal class FileDocument(
    val project: String?, val path: String, base: FileBase, text: String, readOnly: Boolean = false,
) {
    val key = fileKey(project, path)
    val input = TextFieldState(text, TextRange.Zero)
    val scroll = ScrollState(0)
    var readOnly by mutableStateOf(readOnly)
        private set
    var base = base
        private set
    private var plain = normalizeText(base.content)

    /** The text stored on the device for delivery. Null when the server has everything. */
    var kept: String? = null
    var closing = false
    var gone = false
    var checked = System.nanoTime()

    val text: String get() = input.text.toString()
    val dirty: Boolean get() = !readOnly && text != plain

    fun rebase(next: FileBase) {
        base = next
        plain = normalizeText(next.content)
    }

    /** Show what the server has now. Only for a document without edits of its own. */
    @OptIn(ExperimentalFoundationApi::class)
    fun replace(next: FileBase) {
        rebase(next)
        readOnly = next.etag == null
        val at = input.selection.start
        input.edit {
            replace(0, length, plain)
            selection = TextRange(at.coerceAtMost(length))
        }
        input.undoState.clearHistory()
    }

    fun record(): JSONObject = JSONObject().put("key", key).put("path", path)
        .put("project", project ?: JSONObject.NULL).put("before", base.content)
        .put("etag", base.etag ?: JSONObject.NULL).put("content", text)
}

internal data class FilePosition(
    val project: String?, val shared: Boolean, val device: Boolean, val directory: String, val openFile: String?,
    val selection: Set<String>, val permission: Long,
)

/**
 * Saves edited files by itself. Every edit is first written to the encrypted store of this
 * device and then sent as one write that names the original byte digest, so repeating a send
 * after a lost reply or a killed process can never overwrite someone else's change.
 */
internal class FileOutbox(
    private val client: MobileClient,
    private val scope: CoroutineScope,
    private val create: suspend (String?, String, String) -> Unit,
) {
    constructor(client: AuthenticatedClient) : this(
        client, CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate), client::createBlankFile,
    )

    val documents = mutableStateMapOf<String, FileDocument>()
    val held = mutableStateMapOf<String, HeldFile>()

    /** Counts finished deliveries, so a listing behind the editor can show the new size and date. */
    var delivered by mutableIntStateOf(0)
        private set
    var position: FilePosition? = null
    private val uploading = mutableMapOf<String, Action>()

    fun uploadAction(key: String) = uploading[key]

    fun upload(key: String, action: Action, send: suspend () -> Unit) {
        if (key in uploading || action.busy) return
        uploading[key] = action
        action.runIn(scope) {
            try {
                send()
            } finally {
                uploading.remove(key)
                delivered++
            }
        }
    }

    private val storage = Mutex()
    private val network = Mutex()
    private val queue = "files.pending.v1"

    private suspend fun rows() = client.readLocal(queue)?.rows("items").orEmpty()
    private suspend fun store(rows: List<JSONObject>) {
        client.writeLocal(queue, if (rows.isEmpty()) null else JSONObject().put("items", JSONArray(rows)))
    }

    private suspend fun forget(key: String) {
        client.writeLocal(key, null)
        val pending = rows()
        val rest = pending.filterNot { it.text("key") == key }
        if (rest.size != pending.size) store(rest)
    }

    private fun hold(project: String?, path: String, reason: FileHold) {
        held[fileKey(project, path)] = HeldFile(project, path, reason)
    }

    /** Work that has to outlive the screen that started it. */
    fun launch(work: suspend () -> Unit) {
        scope.launch {
            try {
                work()
            } catch (cancel: CancellationException) {
                throw cancel
            } catch (_: Exception) {
                // The text stays in the editor memory or the device store; the next save retries.
            }
        }
    }

    private suspend fun stage(document: FileDocument, force: Boolean = false) {
        if (document.gone) return
        val text = document.text
        if (!document.dirty) {
            if (document.kept != null || force) {
                forget(document.key)
                document.kept = null
                held.remove(document.key)
            }
            return
        }
        if (text == document.kept && !force) return
        client.writeLocal(document.key, document.record())
        val pending = rows()
        if (pending.none { it.text("key") == document.key }) {
            store(pending + JSONObject().put("key", document.key).put("path", document.path)
                .put("project", document.project ?: JSONObject.NULL))
        }
        document.kept = text
    }

    /** Store the current text on this device. Called after each pause in typing. */
    suspend fun keep(document: FileDocument) = storage.withLock { stage(document) }

    /** Store and send. Called when the file is closed or its screen goes away. */
    suspend fun commit(document: FileDocument) {
        try {
            keep(document)
        } catch (cancel: CancellationException) {
            throw cancel
        } catch (failure: Exception) {
            hold(document.project, document.path, FileHold.Refused("端末に書き込めません。" + failureMessage(failure)))
            return
        }
        if (document.kept != null) resume(document.key)
        if (document.closing && documents[document.key] === document && (document.kept != null || !document.dirty)) {
            documents.remove(document.key)
        }
    }

    fun save(document: FileDocument) = launch { commit(document) }

    /** The app is in front again: send what was interrupted, then pick up changes made elsewhere. */
    fun wake(document: FileDocument) = launch {
        commit(document)
        if (System.nanoTime() - document.checked > 3_000_000_000L) refresh(document)
    }

    suspend fun open(project: String?, path: String): FileDocument {
        val key = fileKey(project, path)
        while (true) {
            documents[key]?.let { it.closing = false; return it }
            val kept = storage.withLock { client.readLocal(key) }
            var failure: Exception? = null
            val reply = try {
                readFile(client, project, path, true)
            } catch (cancel: CancellationException) {
                throw cancel
            } catch (error: Exception) {
                if (kept == null) throw error
                failure = error
                null
            }
            // A delivery that ended while the file was being read changes what the reply means.
            if (storage.withLock { client.readLocal(key) }?.toString() != kept?.toString()) continue
            if (documents[key] != null) continue
            val content = reply?.obj()?.text("content")
            val version = reply?.obj()?.let(::editableVersion)
            val edited = kept?.let { normalizeText(it.text("content")) }
            val document = if (kept == null || edited == null || content != null && edited == normalizeText(content)) {
                if (kept != null) storage.withLock { forget(key) }
                held.remove(key)
                FileDocument(project, path, FileBase(requireNotNull(content), version), normalizeText(content),
                    readOnly = version == null)
            } else {
                val before = kept.opt("before") as? String ?: content.orEmpty()
                val etag = kept.stringOrNull("etag")
                when {
                    failure != null -> hold(project, path, fileHold(failure))
                    reply?.offline == true -> hold(project, path, FileHold.Offline)
                    etag == null || etag != version || before != content -> hold(project, path, FileHold.Conflict)
                    else -> held.remove(key)
                }
                FileDocument(project, path, FileBase(before, etag), edited).also { it.kept = edited }
            }
            documents[key] = document
            return document
        }
    }

    suspend fun refresh(document: FileDocument) = network.withLock {
        if (documents[document.key] !== document) return@withLock
        val reply = try {
            readFile(client, document.project, document.path, true)
        } catch (cancel: CancellationException) {
            throw cancel
        } catch (_: Exception) {
            return@withLock
        }
        if (reply.offline || document.gone) return@withLock
        document.checked = System.nanoTime()
        val latest = FileBase(reply.obj().text("content"), editableVersion(reply.obj()))
        if (latest.etag == document.base.etag && latest.content == document.base.content) return@withLock
        when {
            document.readOnly || !document.dirty -> document.replace(latest)
            document.text == normalizeText(latest.content) -> document.rebase(latest)
            else -> {
                hold(document.project, document.path, FileHold.Conflict)
                return@withLock
            }
        }
        keep(document)
    }

    /** The user chose this device's text over the newer one on the server. */
    suspend fun overwrite(document: FileDocument) {
        network.withLock {
            val latest = readFile(client, document.project, document.path, false).obj()
            val version = editableVersion(latest) ?: throw RequestError(400)
            storage.withLock {
                document.rebase(FileBase(latest.text("content"), version))
                stage(document, force = true)
            }
            held.remove(document.key)
        }
        commit(document)
    }

    /** Put this device's text into a new file beside the original and show the server's version again. */
    suspend fun keepBoth(document: FileDocument, name: String) {
        val folder = parentFolder(document.path)
        val target = if (folder.isEmpty()) name else "$folder/$name"
        create(document.project, folder, name)
        val blank = readFile(client, document.project, target, false).obj()
        writeFile(client, document.project, target, blank.text("content"), document.text,
            editableVersion(blank) ?: throw ProtocolError())
        drop(document.key)
        delivered++
    }

    /** The file itself was deleted, renamed or taken from the server again. */
    suspend fun drop(key: String) = network.withLock {
        documents[key]?.gone = true
        storage.withLock { forget(key) }
        held.remove(key)
        documents.remove(key)
        Unit
    }

    /** True while the server lacks an edit of this file, after one more try to send it. */
    suspend fun unsent(key: String): Boolean {
        documents[key]?.let { commit(it) }
        resume(key)
        return storage.withLock { client.readLocal(key) != null || rows().any { it.text("key") == key } }
    }

    /** Edits left from an earlier run are listed even before a connection exists. */
    suspend fun recall() {
        if (client.online.value) return
        for (row in storage.withLock { rows() }) {
            if (row.text("key") !in held) hold(row.stringOrNull("project"), row.text("path"), FileHold.Offline)
        }
    }

    suspend fun list(): List<JSONObject> = storage.withLock { rows() }

    /** Texts kept by older versions have only a hashed key and no path in their payload.
     * Probe the current subtree without following shortcuts. */
    suspend fun hasUnsentUnder(directory: String): Boolean {
        if (list().any { it.stringOrNull("project") == null && it.text("path").startsWith("$directory/") })
            return true
        val folders = ArrayDeque<String>()
        folders.add(directory)
        while (folders.isNotEmpty()) {
            val folder = folders.removeLast()
            val reply = client.get("/api/explorer/list", mapOf("path" to folder, "details" to "0"), cache = false)
            val data = reply.obj()
            val dirs = data.optJSONArray("directories") ?: throw ProtocolError()
            val files = data.optJSONArray("files") ?: throw ProtocolError()
            if (reply.offline || data.opt("success") != true || data.opt("current_path") != folder ||
                data.optBoolean("truncated") || data.optInt("total_items", -1) != dirs.length() + files.length())
                throw ProtocolError()
            val seen = mutableSetOf<String>()
            for (rows in listOf(files, dirs)) for (index in 0 until rows.length()) {
                val row = rows.optJSONObject(index) ?: throw ProtocolError()
                val shortcut = row.optBoolean("is_shortcut")
                val path = row.text(if (shortcut && rows === dirs) "shortcut_path" else "path")
                val name = path.substringAfterLast('/')
                if (parentFolder(path) != folder || name.isEmpty() || name == "." || name == ".." ||
                    '\\' in path || ':' in path || !seen.add(path)) throw ProtocolError()
                if (rows === dirs && !shortcut) {
                    folders.add(path)
                } else {
                    val key = fileKey(null, path)
                    if (documents[key]?.dirty == true || client.readLocal(key) != null) return true
                }
            }
        }
        return false
    }

    /** Text typed while its predecessor was being sent stays, now based on what was just saved. */
    private suspend fun settle(key: String, sent: JSONObject, saved: FileBase) = storage.withLock {
        val document = documents[key]
        if (document != null && document.base.etag == sent.stringOrNull("etag")) document.rebase(saved)
        val current = client.readLocal(key)
        if (current == null || listOf("content", "before", "etag").all { current.opt(it) == sent.opt(it) }) {
            forget(key)
            document?.kept = null
        } else if (current.opt("etag") == sent.opt("etag")) {
            client.writeLocal(key, current.put("before", saved.content).put("etag", saved.etag ?: JSONObject.NULL))
        }
        held.remove(key)
        delivered++
    }

    suspend fun resume(only: String? = null) = network.withLock {
        for (row in storage.withLock { rows() }) {
            val project = row.stringOrNull("project")
            val path = row.text("path")
            val key = fileKey(project, path)
            if (key != row.text("key") || only != null && only != key) continue
            if (only == null && project != null && project != client.projectId.value) continue
            while (true) {
                // Rows written by older versions carry the text themselves.
                val edit = storage.withLock {
                    client.readLocal(key) ?: row.takeIf { it.opt("content") is String }
                        .also { if (it == null) forget(key) }
                } ?: break
                try {
                    val etag = edit.stringOrNull("etag") ?: throw RequestError(409)
                    val saved = writeFile(client, project, path, edit.text("before"), edit.text("content"), etag)
                    settle(key, edit, saved)
                    if (storage.withLock { client.readLocal(key) } == null) break
                } catch (cancel: CancellationException) {
                    throw cancel
                } catch (failure: Exception) {
                    val reason = fileHold(failure)
                    hold(project, path, reason)
                    if (reason == FileHold.Offline) return@withLock
                    break
                }
            }
        }
    }
}
