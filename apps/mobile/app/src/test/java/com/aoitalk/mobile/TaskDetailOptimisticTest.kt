package com.aoitalk.mobile

import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test
import java.time.LocalDate
import java.time.YearMonth

class TaskDetailOptimisticTest {
    @Test fun taskListOverlayReflectsEditsAndDeletesImmediately() {
        val t1 = JSONObject().put("id", "t1").put("title", "旧タイトル").put("status", "todo")
            .put("effective_status", "todo").put("project_id", "p1")
        val t2 = JSONObject().put("id", "t2").put("title", "削除予定").put("status", "todo")
            .put("project_id", "p1")
        val tags = JSONArray().put(JSONObject().put("id", "tag1").put("name", "重要"))
        val patch = JSONObject().put("title", "新タイトル").put("status", "closed").put("tags", tags)

        val result = applyTaskListOverlay(listOf(t1, t2), mapOf("t1" to patch), setOf("t2"))
        assertEquals(1, result.size)
        val updated = result.single()
        assertEquals("新タイトル", updated.text("title"))
        assertEquals("closed", updated.text("status"))
        assertEquals("closed", updated.text("effective_status"))
        assertEquals(1, updated.getJSONArray("tags").length())
    }

    @Test fun calendarOverlayMovesDatesAndAddsNewlyScheduledTasksBeforeSync() {
        val month = YearMonth.of(2026, 12)
        val day15 = LocalDate.of(2026, 12, 15)
        val day18 = LocalDate.of(2026, 12, 18)
        val day20 = LocalDate.of(2026, 12, 20)
        val existing = JSONObject().put("id", "t1").put("title", "打合せ")
            .put("status", "todo").put("start_at", "2026-12-15T09:00:00")
            .put("end_at", "2026-12-15T10:00:00").put("all_day", false).put("project_id", "p1")
        val initialEntries = monthIndex(month, listOf(existing))
        assertEquals(1, initialEntries[day15]?.size)

        val movePatch = JSONObject().put("start_at", "2026-12-18T14:00:00")
            .put("end_at", "2026-12-18T15:00:00").put("status", "closed")
        val unscheduled = JSONObject().put("id", "t2").put("title", "新規予定")
            .put("status", "todo").put("project_id", "p1")
        val newlyScheduled = JSONObject().put("start_at", "2026-12-20T00:00:00")
            .put("all_day", true).put(OVERLAY_ROW, unscheduled)

        val updated = applyCalendarOverlay(
            month = month,
            entries = initialEntries,
            patches = mapOf("t1" to movePatch, "t2" to newlyScheduled),
            deleted = emptySet(),
            filter = mapOf("project_id" to "p1"),
        )
        assertTrue(updated[day15].isNullOrEmpty())
        assertEquals(1, updated[day18]?.size)
        assertEquals("closed", updated[day18]?.single()?.text("status"))
        assertEquals(1, updated[day20]?.size)
        assertEquals("新規予定", updated[day20]?.single()?.text("title"))
    }

    @Test fun rruleParseBuildAndLabelRoundTrip() {
        val built = buildRrule("WEEKLY", 2, setOf("FR", "MO"))
        assertEquals("FREQ=WEEKLY;INTERVAL=2;BYDAY=MO,FR", built)
        val parsed = parseRrule(built)
        assertEquals("WEEKLY", parsed.frequency)
        assertEquals(2, parsed.interval)
        assertEquals(setOf("MO", "FR"), parsed.weekdays)
        assertEquals("2週ごと（月・金）", recurrenceDisplayLabel(built))
        assertEquals("毎日", recurrenceDisplayLabel("FREQ=DAILY"))
        assertNull(buildRrule("", 1, emptySet()))
    }

    @Test fun reconcileDatesKeepsRangeValidAndRespectsAllDay() {
        val (s1, e1) = reconcileTaskDates(
            editingStart = true,
            picked = "2026-12-21 15:00",
            currentStart = "2026-12-21 09:00",
            currentEnd = "2026-12-21 10:00",
            allDay = false,
        )
        assertEquals("2026-12-21 15:00", s1)
        assertEquals("2026-12-21 16:00", e1)

        val (s2, e2) = reconcileTaskDates(
            editingStart = true,
            picked = "2026-12-22",
            currentStart = "2026-12-21 09:00",
            currentEnd = "2026-12-21 10:00",
            allDay = true,
        )
        assertEquals("2026-12-22", s2)
        assertEquals("2026-12-22", e2)
    }

    @Test fun reminderSummaryFormatsStatesCleanly() {
        assertEquals("オフ", reminderSummaryLabel(false, listOf(15)))
        assertEquals("オン（デフォルト）", reminderSummaryLabel(true, emptyList()))
        assertEquals("オン（15分前・1時間前）", reminderSummaryLabel(true, listOf(60, 15)))
    }

    @Test fun selectNewerUpdatedAtPreventsStaleRevision409() {
        val older = "2026-12-21T10:00:00+09:00"
        val newerUtc = "2026-12-21T01:05:00Z" // 10:05+09:00, newer than older
        assertEquals(newerUtc, selectNewerUpdatedAt(older, newerUtc))
        assertEquals(newerUtc, selectNewerUpdatedAt(newerUtc, older))
        assertEquals(older, selectNewerUpdatedAt(null, older))
        assertEquals(older, selectNewerUpdatedAt(older, ""))
    }

    private val before = "2026-12-21T10:00:00"
    private val saved = "2026-12-21T10:05:00"
    private val later = "2026-12-21T11:00:00"

    private fun row(updatedAt: String, title: String = "旧", comment: String = "c1") = JSONObject()
        .put("id", "t1").put("title", title).put("status", "todo").put("priority", "medium")
        .put("updated_at", updatedAt)
        .put("comments", JSONArray().put(JSONObject().put("content", comment)))
        .put("subtasks", JSONArray().put(JSONObject().put("id", "c1").put("status", "todo").put("updated_at", before)))

    private fun TaskOverlayBook.edit(base: JSONObject, patch: JSONObject) =
        beginUpdate("t1", base, patch, patch, base.text("updated_at"))

    private fun TaskOverlayBook.shown(server: JSONObject) =
        tasks.value["t1"]?.let { mergeTaskOverlay(server, it) } ?: server

    @Test fun overlayKeepsOnlyEditedFieldsAndNeverOverwritesServerValues() {
        val book = TaskOverlayBook()
        book.persisted(book.edit(row(before), JSONObject().put("title", "新")))

        val overlay = book.tasks.value.getValue("t1")
        assertEquals(listOf("title"), overlayFields(overlay))

        val merged = book.shown(row(later, title = "サーバー", comment = "c2"))
        assertEquals("新", merged.text("title")) // still unsent, so the local value stays on top
        assertEquals(later, merged.text("updated_at"))
        assertEquals("c2", merged.getJSONArray("comments").getJSONObject(0).text("content"))
    }

    @Test fun acknowledgedOverlayIsReleasedForRowsThatAlreadyHaveTheWrite() {
        val book = TaskOverlayBook()
        book.persisted(book.edit(row(before), JSONObject().put("title", "新").put("status", "closed")))
        book.confirm("t1", saved, emptySet())

        // A cached row from before the write still shows the saved values.
        val stale = book.shown(row(before))
        assertEquals("新", stale.text("title"))
        assertEquals("closed", stale.text("effective_status"))
        assertEquals(before, stale.text("updated_at"))

        // The fetched row, and later changes made elsewhere, win without a manual sync.
        assertEquals("旧", book.shown(row(saved)).text("title"))
        val web = book.shown(row(later, title = "Webで変更", comment = "c3"))
        assertEquals("Webで変更", web.text("title"))
        assertEquals("todo", web.text("status"))
        assertEquals("c3", web.getJSONArray("comments").getJSONObject(0).text("content"))
    }

    @Test fun newEditAfterAcknowledgementDoesNotReviveOldValuesOverNewerRows() {
        val book = TaskOverlayBook()
        book.persisted(book.edit(row(before), JSONObject().put("title", "新")))
        book.confirm("t1", saved, emptySet())
        book.persisted(book.edit(row(saved, title = "新"), JSONObject().put("priority", "high")))

        val web = book.shown(row(later, title = "Webで変更"))
        assertEquals("Webで変更", web.text("title"))
        assertEquals("high", web.text("priority"))
    }

    @Test fun overlayStaysPendingWhileAnotherWriteIsQueuedOrNotYetStored() {
        val book = TaskOverlayBook()
        val first = book.edit(row(before), JSONObject().put("title", "一"))
        book.persisted(first)
        book.confirm("t1", saved, setOf("t1"))
        assertFalse(book.tasks.value.getValue("t1").has(OVERLAY_CONFIRMED_AT))

        val second = book.edit(row(before), JSONObject().put("priority", "high"))
        book.confirm("t1", saved, emptySet())
        assertEquals("high", book.shown(row(later)).text("priority"))

        // A pull that finishes before the queue insert must not drop the edit either.
        book.retain(emptySet())
        assertTrue("t1" in book.tasks.value)
        book.persisted(second)
        book.retain(emptySet())
        assertTrue(book.tasks.value.isEmpty())
    }

    @Test fun failedLocalSaveRollsBackThatEditAndKeepsItForRetry() {
        val book = TaskOverlayBook()
        book.persisted(book.edit(row(before), JSONObject().put("title", "保存済み")))
        val failing = book.edit(row(before), JSONObject().put("description", "長い説明"))
        val later = book.edit(row(before), JSONObject().put("priority", "high"))
        book.failed(failing, "端末への保存に失敗しました。")
        book.persisted(later)

        val overlay = book.tasks.value.getValue("t1")
        assertFalse(overlay.has("description"))
        assertEquals("保存済み", overlay.text("title"))
        assertEquals("high", overlay.text("priority"))
        val failure = book.failures.value.getValue("t1")
        assertEquals("長い説明", failure.apiPatch.text("description"))
        assertEquals("端末への保存に失敗しました。", failure.message)

        // Storing a new value for the same field supersedes the failed one.
        book.persisted(book.edit(row(before), JSONObject().put("description", "短い説明")))
        assertTrue(book.failures.value.isEmpty())
    }

    @Test fun failedLocalDeleteBringsTheTaskBack() {
        val book = TaskOverlayBook()
        book.persisted(book.edit(row(before), JSONObject().put("title", "新")))
        val delete = book.beginDelete("t1", before)
        assertTrue("t1" in book.deleted.value)

        book.failed(delete, "失敗")
        assertTrue(book.deleted.value.isEmpty())
        assertEquals("新", book.tasks.value.getValue("t1").text("title"))
        assertTrue(book.failures.value.getValue("t1").delete)
    }

    @Test fun closingWithSubtasksShowsChildrenClosedUntilAcknowledgedOrFailed() {
        val patch = JSONObject().put("status", "closed").put("close_incomplete_subtasks", true)
        val display = JSONObject().put("status", "closed")
        val child = row(before).getJSONArray("subtasks").getJSONObject(0)
        fun TaskOverlayBook.child() = tasks.value["c1"]?.let { mergeTaskOverlay(child, it) } ?: child

        val book = TaskOverlayBook()
        val ticket = book.beginUpdate("t1", row(before), patch, display, before)
        assertEquals("closed", book.child().text("status"))
        book.persisted(ticket)
        book.retain(setOf("t1"))
        assertEquals("closed", book.child().text("effective_status"))
        book.confirm("t1", saved, emptySet())
        assertEquals("closed", book.child().text("status"))
        assertTrue(book.tasks.value.getValue("c1").has(OVERLAY_CONFIRMED_AT))

        val failing = TaskOverlayBook()
        failing.failed(failing.beginUpdate("t1", row(before), patch, display, before), "失敗")
        assertEquals("todo", failing.child().text("status"))
        assertTrue(failing.tasks.value.isEmpty())
    }

    @Test fun restartRestoresPendingFieldsFromTheQueue() {
        fun write(seq: Long, action: String, id: String, payload: JSONObject) = PendingWrite(seq, "op$seq", "queued",
            JSONObject().put("table", "tasks").put("action", action).put("entity_id", id).put("payload", payload))
        val book = TaskOverlayBook()
        book.restore(listOf(
            write(1, "update", "t1", JSONObject().put("title", "一")),
            write(2, "update", "t1", JSONObject().put("status", "closed")),
            write(3, "delete", "t2", JSONObject()),
        ))
        val merged = book.shown(row(later))
        assertEquals("一", merged.text("title"))
        assertEquals("closed", merged.text("effective_status"))
        assertEquals(setOf("t2"), book.deleted.value)
    }

    @Test fun retryableErrorIsDistinguishedFromWritesThatNeedReview() {
        fun write(state: String) = PendingWrite(1, "op", state, JSONObject())
        fun status(vararg states: String) = taskSyncStatusOf(states.map(::write), saved = false, localFailure = false)

        assertEquals(TaskSyncStatus.RETRYABLE_ERROR, status("retry"))
        for (state in listOf("conflict", "rejected", "unknown")) {
            assertEquals(TaskSyncStatus.NEEDS_REVIEW, status(state))
            assertEquals(TaskSyncStatus.NEEDS_REVIEW, status("retry", state))
        }
        assertEquals(TaskSyncStatus.SAVING, status("queued"))
        assertEquals(TaskSyncStatus.IDLE, status())
        assertEquals(TaskSyncStatus.SAVED, taskSyncStatusOf(emptyList(), saved = true, localFailure = false))
        assertEquals(TaskSyncStatus.LOCAL_ERROR, taskSyncStatusOf(emptyList(), saved = true, localFailure = true))
    }

    @Test fun truncatedDescriptionIsNeverSent() {
        val patch = taskTextPatch("新", "抜粋を編集", "旧", "抜粋", descriptionEditable = false)
        assertEquals("新", patch.text("title"))
        assertFalse(patch.has("description"))
        assertEquals("全文", taskTextPatch("旧", "全文", "旧", "", descriptionEditable = true).text("description"))
        assertEquals(0, taskTextPatch("  ", "同じ", "旧", "同じ", descriptionEditable = true).length())
    }

    @Test fun occurrenceRevisionFollowsThePatchResponseForTheNextEdit() {
        val task = JSONObject().put("id", "t1").put("project_id", "p1")
        val selected = JSONObject().put("id", "o1").put("task_id", "t1").put("occurrence", true)
            .put("start_at", "2026-12-21T09:00:00").put("status", "todo").put("updated_at", before)
        val response = JSONObject().put("id", "o1").put("task_id", "t1")
            .put("start_at", "2026-12-22T09:00:00").put("status", "closed").put("updated_at", saved)
        val panel = JSONObject().put("id", "t1").put("project_id", "p1").put("occurrences", JSONArray().put(response))

        assertFalse(occurrenceMatches(panel, task, selected))
        val next = adoptOccurrence(selected, response)
        assertTrue(occurrenceMatches(panel, task, next))
        assertTrue(next.getBoolean("occurrence"))
        assertSame(next, selectNewerRow(selected, next))
        assertSame(next, selectNewerRow(next, selected))
    }

    @Test fun acknowledgedOccurrenceOverlayDoesNotHideLaterServerChanges() {
        val pending = mergeTaskOverlay(JSONObject(), JSONObject().put("status", "closed"))
        val confirmed = requireNotNull(confirmOverlay(pending, saved))
        fun occurrence(updatedAt: String) = JSONObject().put("status", "todo").put("updated_at", updatedAt)

        assertEquals("closed", mergeTaskOverlay(occurrence(before), confirmed).text("status"))
        assertEquals("todo", mergeTaskOverlay(occurrence(later), confirmed).text("status"))
        assertNull(confirmOverlay(pending, null))
    }
}
