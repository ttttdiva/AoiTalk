package com.aoitalk.mobile

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertSame
import org.junit.Assert.assertTrue
import org.junit.Test
import java.time.LocalDate
import java.time.LocalTime

class GuestEditorTest {
    @Test fun taskEditKeepsBaselineAndDraftSeparateUntilClosed() {
        val model = GuestTaskEditor()
        val row = GuestTask("one", "元の名前", "元の説明")
        model.open(row, existing = true)
        val draft = requireNotNull(model.edit)
        draft.title.value = "変更"
        draft.memo.value = "改行\nあり"
        draft.done.value = true
        draft.start.value = "2026-12-15 09:00"
        draft.end.value = "2026-12-16 18:00"
        draft.allDay.value = true
        draft.alerts.value = GuestAlerts(enabled = false)
        val retained = requireNotNull(model.edit)
        assertSame(row,retained.original)
        assertEquals("変更",retained.title.value)
        assertEquals("改行\nあり",retained.memo.value)
        assertTrue(retained.done.value)
        assertTrue(retained.allDay.value)
        assertFalse(retained.alerts.value.enabled)
        assertEquals("2026-12-15 09:00",retained.start.value)
        assertEquals("2026-12-16 18:00",retained.end.value)
        assertEquals("元の説明",row.memo)
        model.close()
        assertNull(model.edit)
    }

    @Test fun newCalendarTaskKeepsItsDateAndNeverBecomesAnUpdate() {
        val day = LocalDate.of(2026,12,15)
        val calendar = GuestTaskEditor()
        calendar.day.value = day
        calendar.open(GuestTask("new","", schedule = GuestSchedule(day,day,LocalTime.of(9,0),LocalTime.of(10,0))),false)
        calendar.edit!!.title.value = "予定"
        assertEquals(day,calendar.day.value)
        assertEquals("2026-12-15 09:00",calendar.edit!!.start.value)
        assertEquals("予定",calendar.edit!!.title.value)
        assertNull(calendar.edit!!.original)
        assertNull(GuestTaskEditor().edit)
        calendar.close()
        assertNull(calendar.edit)
    }

    @Test fun noteKeepsOriginalAndClearsBothCopiesAfterFinish() {
        val editor = GuestNoteEditor()
        val original = LocalLibraryNote("memo", "題名", "本文")
        editor.open(original)
        editor.draft = original.copy(title = "編集後", body = "未保存の本文")
        assertSame(original,editor.original)
        assertEquals("編集後",editor.draft?.title)
        assertEquals("未保存の本文",editor.draft?.body)
        editor.open(null)
        assertNull(editor.original)
        assertNull(editor.draft)
    }
}
