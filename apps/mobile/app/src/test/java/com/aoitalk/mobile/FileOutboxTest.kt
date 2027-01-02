package com.aoitalk.mobile

import com.aoitalk.mobile.chat.SyntheticClient
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.runBlocking
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test

class FileOutboxTest {
    private val originalVersion = "a".repeat(64)
    private val path = "_users/user_u/note.md"
    private val key = fileKey(null, path)

    private val scope = CoroutineScope(Dispatchers.Unconfined)
    private val files = linkedMapOf<String, String>()
    private fun digest(content: String) = sha256(content.toByteArray())

    private fun outbox(client: SyntheticClient) = FileOutbox(client, scope) { _, folder, name ->
        check(files.putIfAbsent("$folder/$name", "") == null)
    }

    /** A server with the same rule as the real one: a write names the digest it replaces. */
    private fun serve(client: SyntheticClient, beforeWrite: suspend () -> Unit = {}) {
        client.read = { url, query ->
            assertEquals("/api/explorer/content", url)
            val content = files[query["path"]] ?: throw RequestError(400)
            JSONObject().put("success", true).put("content", content).put("editable", true).put("etag", digest(content))
        }
        client.write = { method, url, body ->
            assertEquals("PUT /api/explorer/save", "$method $url")
            beforeWrite()
            val target = requireNotNull(body).getString("path")
            if (digest(files.getValue(target)) != body.getString("etag")) throw RequestError(409)
            files[target] = body.getString("content")
            JSONObject().put("success", true).put("etag", digest(body.getString("content")))
        }
    }

    private fun FileDocument.type(value: String) = input.edit { replace(0, length, value) }
    private fun puts(client: SyntheticClient) = client.log.count { it.startsWith("PUT ") }

    private fun listing(folder: String, child: String, directory: Boolean) =
        JSONObject().put("success", true).put("current_path", folder).put("total_items", 1)
            .put("directories", org.json.JSONArray()).put("files", org.json.JSONArray())
            .apply { getJSONArray(if (directory) "directories" else "files").put(JSONObject().put("path", child)) }

    @Test fun protectsOldPathlessTextAndQueuedEditBeforeChangingFolder() = runBlocking<Unit> {
        val client = SyntheticClient()
        val files = outbox(client)
        val folder = "_projects/共有"
        val nested = "$folder/子"
        val file = "$nested/原稿.md"
        val key = fileKey(null, file)
        client.read = { endpoint, query ->
            assertEquals("/api/explorer/list", endpoint)
            when (query["path"]) {
                folder -> listing(folder, nested, true)
                nested -> listing(nested, file, false)
                else -> error("outside subtree")
            }
        }
        val draft = JSONObject().put("before", "original").put("content", "draft").put("etag", originalVersion)
        client.writeLocal(fileKey(null, "${folder}2/原稿.md"), draft)
        assertFalse(files.hasUnsentUnder(folder))
        client.writeLocal(key, draft)
        assertTrue(files.hasUnsentUnder(folder))
        client.writeLocal(key, null)
        assertFalse(files.hasUnsentUnder(folder))
        FileDocument(null, file, FileBase("original", originalVersion), "original")
            .also { it.type("draft") }.let { files.keep(it) }
        client.read = { _, _ -> error("queued edit already identifies its path") }
        assertTrue(files.hasUnsentUnder(folder))
    }

    @Test fun skipsShortcutTargetsAndRejectsIncompleteOrEscapingListings() = runBlocking<Unit> {
        val client = SyntheticClient()
        val files = outbox(client)
        val shortcut = listing("folder", "D:/outside", true)
        shortcut.getJSONArray("directories").getJSONObject(0).put("is_shortcut", true)
            .put("shortcut_path", "folder/link.lnk")
        client.read = { _, query -> assertEquals("folder", query["path"]); shortcut }
        assertFalse(files.hasUnsentUnder("folder"))
        for (bad in listOf(listing("folder", "other", true), listing("folder", "folder/..", true),
            listing("folder", "folder/a", false).put("truncated", true),
            listing("folder", "folder/a", false).put("total_items", 2))) {
            client.read = { _, _ -> bad }
            assertTrue(runCatching { files.hasUnsentUnder("folder") }.exceptionOrNull() is ProtocolError)
        }
    }

    @Test fun closingSavesOnceAndAnUntouchedFileIsNeverWritten() = runBlocking<Unit> {
        val client = SyntheticClient()
        val outbox = outbox(client)
        files[path] = "\uFEFF一行目\r\n二行目"
        serve(client)
        val untouched = outbox.open(null, path)
        assertEquals("一行目\n二行目", untouched.text)
        untouched.closing = true
        outbox.commit(untouched)
        assertEquals(0, puts(client))
        assertTrue(client.records.isEmpty())
        assertTrue(outbox.documents.isEmpty())

        val edited = outbox.open(null, path)
        edited.type("書き直した")
        outbox.keep(edited)
        assertEquals("書き直した", client.readLocal(key)?.getString("content"))
        assertEquals(0, puts(client))
        edited.closing = true
        outbox.commit(edited)
        assertEquals("書き直した", files[path])
        assertEquals(1, puts(client))
        assertTrue(client.records.isEmpty())
        assertTrue(outbox.held.isEmpty())
        assertTrue(outbox.documents.isEmpty())
    }

    @Test fun editTypedBackToTheOriginalLeavesNothingToSend() = runBlocking<Unit> {
        val client = SyntheticClient()
        val outbox = outbox(client)
        files[path] = "original"
        serve(client)
        val document = outbox.open(null, path)
        document.type("other")
        outbox.keep(document)
        document.type("original")
        outbox.commit(document)
        assertTrue(client.records.isEmpty())
        assertEquals(0, puts(client))
    }

    @Test fun offlineEditSurvivesANewProcessAndIsSentOnReconnect() = runBlocking<Unit> {
        val client = SyntheticClient()
        val first = outbox(client)
        files[path] = "original"
        serve(client)
        val document = first.open(null, path)
        document.type("電車の中で書いた")
        val online = client.read
        client.read = { _, _ -> throw java.io.IOException() }
        document.closing = true
        first.commit(document)
        assertEquals("original", files[path])
        assertEquals(FileHold.Offline, first.held[key]?.reason)

        val second = outbox(client)
        second.recall()
        assertEquals(FileHold.Offline, second.held[key]?.reason)
        assertEquals("電車の中で書いた", second.open(null, path).text)
        client.read = online
        second.resume()
        assertEquals("電車の中で書いた", files[path])
        assertFalse(second.documents.getValue(key).dirty)
        assertTrue(client.records.isEmpty())
        assertTrue(second.held.isEmpty())
    }

    @Test fun lostReplyIsConfirmedWithoutWritingTwice() = runBlocking<Unit> {
        val client = SyntheticClient()
        val outbox = outbox(client)
        files[path] = "original"
        serve(client)
        val document = outbox.open(null, path)
        document.type("next")
        val write = client.write
        client.write = { method, url, body -> write(method, url, body); throw java.io.IOException() }
        outbox.commit(document)
        assertEquals("next", files[path])
        assertNotNull(client.readLocal(key))
        outbox.resume()
        assertEquals(1, puts(client))
        assertTrue(client.records.isEmpty())
        assertEquals(digest("next"), document.base.etag)
    }

    @Test fun changeElsewhereIsNeverOverwrittenSilently() = runBlocking<Unit> {
        val client = SyntheticClient()
        val outbox = outbox(client)
        files[path] = "original"
        serve(client)
        val document = outbox.open(null, path)
        document.type("mine")
        files[path] = "theirs"
        document.closing = true
        outbox.commit(document)
        outbox.resume()
        assertEquals("theirs", files[path])
        assertEquals(0, puts(client))
        assertEquals(FileHold.Conflict, outbox.held[key]?.reason)

        val again = outbox.open(null, path)
        assertEquals("mine", again.text)
        assertEquals(FileHold.Conflict, outbox.held[key]?.reason)
        outbox.keepBoth(again, "note (スマホ).md")
        assertEquals("theirs", files[path])
        assertEquals("mine", files["_users/user_u/note (スマホ).md"])
        assertTrue(client.records.isEmpty())
        assertTrue(outbox.held.isEmpty())
        assertEquals("theirs", outbox.open(null, path).text)
    }

    @Test fun chosenOverwriteReplacesExactlyTheVersionThatWasRead() = runBlocking<Unit> {
        val client = SyntheticClient()
        val outbox = outbox(client)
        files[path] = "original"
        serve(client)
        val document = outbox.open(null, path)
        document.type("mine")
        files[path] = "theirs"
        outbox.commit(document)
        outbox.overwrite(document)
        assertEquals("mine", files[path])
        assertTrue(client.records.isEmpty())
        assertTrue(outbox.held.isEmpty())
    }

    @Test fun textTypedDuringASaveIsSentNextOnTopOfIt() = runBlocking<Unit> {
        val client = SyntheticClient()
        val outbox = outbox(client)
        files[path] = "original"
        val document = FileDocument(null, path, FileBase("original", digest("original")), "original")
        outbox.documents[key] = document
        var first = true
        serve(client) {
            if (first) {
                first = false
                document.type("AB")
                outbox.keep(document)
            }
        }
        document.type("A")
        outbox.commit(document)
        assertEquals("AB", files[path])
        assertEquals(2, puts(client))
        assertFalse(document.dirty)
        assertTrue(client.records.isEmpty())
        assertTrue(outbox.held.isEmpty())
    }

    @Test fun openFilePicksUpOutsideChangesOnlyWithoutEdits() = runBlocking<Unit> {
        val client = SyntheticClient()
        val outbox = outbox(client)
        files[path] = "original"
        serve(client)
        val document = outbox.open(null, path)
        files[path] = "from the PC"
        outbox.refresh(document)
        assertEquals("from the PC", document.text)
        assertFalse(document.dirty)
        document.type("mine")
        files[path] = "from the PC again"
        outbox.refresh(document)
        assertEquals("mine", document.text)
        assertEquals(FileHold.Conflict, outbox.held[key]?.reason)
    }

    @Test fun unreadableOrPartialFileIsReadOnlyAndAFailedReadOpensNothing() = runBlocking<Unit> {
        val client = SyntheticClient()
        val outbox = outbox(client)
        client.read = { _, _ -> JSONObject().put("content", "先頭だけ").put("editable", true)
            .put("truncated", true).put("etag", originalVersion) }
        val partial = outbox.open(null, path)
        partial.type("")
        partial.closing = true
        outbox.commit(partial)
        assertTrue(partial.readOnly)
        assertTrue(client.records.isEmpty())
        client.read = { _, _ -> throw java.io.IOException() }
        assertTrue(runCatching { outbox.open(null, path) }.exceptionOrNull() is java.io.IOException)
        assertTrue(outbox.documents.isEmpty())
    }

    @Test fun rowsWrittenByOlderVersionsAreStillDeliveredOnce() = runBlocking<Unit> {
        for (attempted in listOf(false, true)) {
            val client = SyntheticClient()
            val outbox = outbox(client)
            files[path] = "original"
            serve(client)
            val row = JSONObject().put("key", key).put("path", path).put("project", JSONObject.NULL)
                .put("before", "original").put("content", "A").put("etag", digest("original")).put("attempted", attempted)
            client.writeLocal("files.pending.v1", JSONObject().put("items", org.json.JSONArray(listOf(row))))
            outbox.resume()
            outbox.resume()
            assertEquals("A", files[path])
            assertEquals(1, puts(client))
            assertTrue(client.records.isEmpty())
        }
    }

    @Test fun refusedSaveKeepsTheTextAndSaysWhy() = runBlocking<Unit> {
        val client = SyntheticClient()
        val outbox = outbox(client)
        files[path] = "original"
        serve(client)
        val document = outbox.open(null, path)
        document.type("𠮷")
        client.write = { _, _, _ -> throw RequestError(400, detail = "この文字コードでは保存できません") }
        document.closing = true
        outbox.commit(document)
        assertTrue((outbox.held[key]?.reason as FileHold.Refused).message.contains("文字コード"))
        assertEquals("𠮷", client.readLocal(key)?.getString("content"))
        assertTrue(outbox.unsent(key))
        outbox.drop(key)
        assertTrue(client.records.isEmpty())
    }

    @Test fun secondCopyKeepsItsExtension() {
        val at = java.time.LocalDateTime.of(2026, 12, 29, 0, 15)
        assertEquals("memo (スマホ 1229-0015).md", bothName("memo.md", at))
        assertEquals("memo (スマホ 1229-0015)", bothName("memo", at))
    }

    @Test fun deviceTextIsStoredWithoutTouchingOthersAndNeverReplacesAnotherChange() {
        val library = JSONObject().put("files", JSONObject().put("a.md", "1").put("b.md", "2"))
        val edit = LocalTextEdit("a.md", "1")
        assertNull(edit.storedIn(library))
        edit.input.edit { replace(0, length, "10") }
        val next = requireNotNull(edit.storedIn(library))
        assertEquals("""{"a.md":"10","b.md":"2"}""", next.getJSONObject("files").toString())
        assertEquals("1", library.getJSONObject("files").getString("a.md"))
        assertNotNull(edit.storedIn(library))
        edit.stored()
        assertNull(edit.storedIn(next))
        edit.input.edit { replace(0, length, "11") }
        next.getJSONObject("files").put("a.md", "changed")
        val both = requireNotNull(edit.storedIn(next)).getJSONObject("files")
        assertEquals("changed", both.getString("a.md"))
        assertEquals("11", both.getString("a (2).md"))
    }
}
