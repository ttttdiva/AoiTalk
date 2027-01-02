package com.aoitalk.mobile

import com.aoitalk.mobile.chat.SyntheticClient
import java.io.IOException
import kotlinx.coroutines.runBlocking
import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test

class ProjectBoardTest {
    private val now = "2026-04-02T09:30:00"
    private fun conflict(key: String, level: String, cross: Boolean, vararg projects: String) = JSONObject("""
        {"key":"$key","fingerprint":"f-$key","kind":"due_day","level":"$level","cross_space":$cross,"summary":"$key","dismissed":false}""")
        .put("members", JSONArray(projects.map { JSONObject().put("project_id", it).put("task_id", "task-$it") }))
    private fun answer(vararg conflicts: JSONObject) = JSONObject("""{"generated_at":"$now","spaces":[],"projects":[
        {"id":"a","purpose":{"text":"配線を1つにまとめる","source":"manual"},"next":[{"title":"寸法を測る","end_at":"2026-04-09T00:00:00"}],"schedule":[]},
        {"id":"b","purpose":{"text":"","source":"none"},"next":[],"schedule":[{"date":"2026-04-03"}]},
        {"id":"c","purpose":{"text":"","source":"none"},"next":[],"schedule":[]}]}""").put("conflicts", JSONArray(conflicts.toList()))
    private fun project(id: String, space: String?, done: Boolean = false) = JSONObject().put("id", id).put("name", "案件$id")
        .put("space_id", space ?: JSONObject.NULL).put("is_completed", done)
    private fun task(json: String) = JSONObject(json)

    @Test fun numbersKeepServerOrderAndPutOtherSpacesLast() {
        val board = ProjectBoard(answer(conflict("x", "act", true, "a", "z"), conflict("y", "act", false, "a", "b"),
            conflict("off", "warn", false, "a", "b").put("dismissed", true)), false, "s")
        assertEquals(listOf("y", "x"), board.open.map { it.text("key") })
        assertEquals(1, board.number(board.ofProject("b").single()))
        assertEquals(listOf(1, 2), board.ofTask("task-a").map(board::number))
        assertEquals(listOf("off"), board.hidden.map { it.text("key") })
        assertEquals(listOf("x", "y"), ProjectBoard(answer(conflict("x", "act", true, "a"), conflict("y", "act", false, "a")), false, "")
            .open.map { it.text("key") })
    }

    @Test fun projectsFollowScopeConflictAndDateAndSearchReachesPurposeAndTasks() {
        val rows = listOf(project("a", "s"), project("b", "s"), project("c", "s"), project("d", "t"), project("e", null), project("f", "s", true))
        val board = ProjectBoard(answer(conflict("y", "act", false, "c", "z")), false, "s")
        fun ids(scope: String = "s", search: String = "", completed: Boolean = false) =
            boardProjects(rows, board, scope, search, completed).map { it.text("id") }
        assertEquals(listOf("c", "b", "a"), ids())
        assertEquals(listOf("c", "b", "a", "f"), ids(completed = true))
        assertEquals(listOf("a"), ids(search = "配線"))
        assertEquals(listOf("a"), ids(search = "寸法"))
        assertEquals(listOf("f"), ids(search = "案件f"))
        assertEquals(listOf("e"), ids(NO_SPACE))
        assertEquals(5, ids("").size)
        assertEquals(3, boardProjects(rows, null, "s", "", false).size)
    }

    @Test fun taskTimesReadTheSameAsTheWeb() {
        fun text(json: String) = taskWhen(task(json), now).text
        assertEquals("4/3 10:00", text("""{"status":"todo","start_at":"2026-04-03T10:00:00","end_at":"2026-04-03T12:00:00"}"""))
        assertEquals("4/9", text("""{"status":"todo","start_at":"2026-04-03T10:00:00","end_at":"2026-04-09T12:00:00"}"""))
        assertEquals("4/3〜", text("""{"status":"todo","start_at":"2026-04-03T10:00:00"}"""))
        assertEquals("", text("""{"status":"todo"}"""))
        assertEquals("5日動きなし", text("""{"status":"blocked","idle_days":5,"end_at":"2026-04-01T00:00:00"}"""))
        assertEquals("統合待ち", text("""{"status":"todo","card":"unintegrated"}"""))
        assertTrue(taskWhen(task("""{"status":"todo","end_at":"2026-04-02T09:00:00"}"""), now).late)
        assertFalse(taskWhen(task("""{"status":"todo","end_at":"2026-04-02T00:00:00","all_day":true}"""), now).late)
        assertEquals("今日", updatedLabel("2026-04-01T15:30:00Z", "2026-04-02"))
        assertEquals("昨日", updatedLabel("2026-04-01T14:30:00", "2026-04-02"))
        assertEquals("—", updatedLabel(null, "2026-04-02"))
    }

    @Test fun boardIsCachedPerScopeAndMalformedAnswersAreRejected() = runBlocking {
        val client = SyntheticClient()
        val queries = mutableListOf<Map<String, String>>()
        client.read = { path, query -> assertEquals("/api/project-board", path); queries += query; answer() }
        client.projectBoard("")
        client.projectBoard("s")
        assertEquals(listOf(emptyMap(), mapOf("space_id" to "s")), queries)
        assertTrue(cacheAllowed("/api/project-board"))
        client.read = { _, _ -> JSONObject().put("projects", "x") }
        assertThrows(ProtocolError::class.java) { runBlocking { client.projectBoard("s") } }
        client.read = { _, _ -> throw IOException("down") }
        assertThrows(IOException::class.java) { runBlocking { client.projectBoard("s") } }
        Unit
    }

    @Test fun editsSendOnlyTheChangedFieldAndCheckTheReceipt() = runBlocking {
        val client = SyntheticClient()
        val sent = mutableListOf<Triple<String, String, String>>()
        var reply = JSONObject("""{"success":true,"project":{"id":"a"}}""")
        client.write = { method, path, body -> sent += Triple(method, path, body.toString()); reply }
        client.saveProjectMetadata("a", "purpose", null)
        assertEquals(Triple("PATCH", "/api/projects/a", """{"project_metadata":{"purpose":null}}"""), sent.last())
        client.dismissConflicts(listOf(conflict("k", "act", false)), true)
        assertEquals("""{"project_board":{"dismissed":{"k":"f-k"}}}""", sent.last().third)
        client.dismissConflicts(listOf(conflict("k", "act", false)), false)
        assertTrue(JSONObject(sent.last().third).getJSONObject("project_board").getJSONObject("dismissed").isNull("k"))
        reply = JSONObject("""{"committed":true,"operation_id":"op"}""")
        client.addProjectTask("op", "a", "寸法を測る")
        assertEquals("/api/tasks/operations/op", sent.last().second)
        assertEquals("a", JSONObject(sent.last().third).getJSONObject("payload").text("project_id"))
        reply = JSONObject("""{"committed":false}""")
        assertThrows(ProtocolError::class.java) { runBlocking { client.addProjectTask("op", "a", "寸法を測る") } }
        assertNull(reply.stringOrNull("operation_id"))
    }

    @Test fun missingPurposeIsOnlyReportedFromALoadedBoard() {
        assertEquals("目的は未記入です", purposeMissing(known = true, failed = false))
        assertEquals("目的を確認できませんでした", purposeMissing(known = false, failed = true))
        assertEquals("読み込み中…", purposeMissing(known = false, failed = false))
    }
}
