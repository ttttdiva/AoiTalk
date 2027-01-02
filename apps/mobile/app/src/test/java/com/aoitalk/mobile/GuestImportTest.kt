package com.aoitalk.mobile

import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class GuestImportTest {
    private val source = "c6f06434-1525-4d30-873a-489470caf94d"
    private val session = "c79b931a-e474-48ec-aede-474fc43a2ece"
    private val local = "local-default-project"

    private fun task() = JSONObject().put("id",source).put("project_id",local).put("title","提出する")
        .put("description","下書き").put("end_at","2026-09-01").put("status","closed")
        .put("created_by",JSONObject.NULL).put("deleted_at",JSONObject.NULL)
        .put("task_metadata", JSONObject().put("mobile_sync_status","local_only").toString())

    private fun metadata() = JSONObject().put("local_only",true).put("anonymous_only",true)
        .put("pending",false).put("message_state","local-draft").put("delivery_route","server")

    private fun draft() = JSONObject().put("id",source).put("session_id",session)
        .put("user_id","").put("project_id",JSONObject.NULL).put("role","user").put("is_group_chat",0)
        .put("session_deleted",JSONObject.NULL).put("deleted_at",JSONObject.NULL)
        .put("session_metadata",JSONObject().put("local_only",true).toString())
        .put("message_metadata",metadata().toString()).put("content","書きかけの原稿")

    @Test fun cancelledTasksCannotBecomeActiveWithReminders() {
        for (status in listOf("cancelled","canceled")) {
            val row = task().put("status",status).put("end_at","2099-08-12T10:30:00")
                .put("notifications_enabled",true).put("reminder_offsets","[5]")
            assertNull(anonymousTask(row))
        }
    }

    @Test fun requiresExplicitLocalProjectAndTaskMetadata() {
        val project = JSONObject().put("id",local).put("owner_id",JSONObject.NULL).put("space_id",JSONObject.NULL)
            .put("deleted_at",JSONObject.NULL).put("project_metadata",JSONObject().put("local_only",true).toString())
        assertTrue(anonymousProject(project))
        assertFalse(anonymousProject(project.put("owner_id","user")))
        val saved = JSONObject(requireNotNull(anonymousTask(task())).content)
        assertEquals("2026-09-01",saved.getString("due"))
        assertTrue(saved.getBoolean("done"))
        assertEquals("下書き",saved.getString("memo"))
        for (key in listOf("project_id","created_by","deleted_at","parent_task_id","archived_at","task_metadata")) {
            assertNull(anonymousTask(task().put(key,"other")))
        }
        assertNull(anonymousTask(task().put("task_metadata",JSONObject().put("mobile_sync_status","pending").toString())))
    }

    @Test fun neverAdoptAnAuthenticatedOrQueuedMessage() {
        assertNotNull(anonymousMessage(draft(),false))
        val bound = draft().put("project_id",local)
        assertNull(anonymousMessage(bound,false))
        assertNotNull(anonymousMessage(bound,true))
        for (key in listOf("user_id","project_id","agent_id","role","deleted_at","session_deleted")) {
            assertNull(anonymousMessage(draft().put(key,"other"),true))
        }
        val invalid = listOf(
            metadata().put("anonymous_only",false), metadata().put("pending",true),
            metadata().put("dispatch_auth_scope","auth:someone"), metadata().put("direct_cloud",true),
            metadata().put("message_state","queued"), metadata().put("local_only",false),
            metadata().put("__aoitalk_general_sync_scope","other"),
        )
        for (meta in invalid) assertNull(anonymousMessage(draft().put("message_metadata",meta.toString()),true))
    }

    @Test fun importPreservesEditedAndUnsentGuestContent() {
        val record = requireNotNull(anonymousMessage(draft(),false))
        val initial = JSONObject().put("drafts",JSONArray().put(JSONObject().put("id","my-id").put("body","原本")))
        val saved = appendGuestRows(initial,"drafts",listOf(record,record))
        val rows = saved.getJSONArray("drafts")
        assertEquals(2,rows.length())
        assertEquals("原本",rows.getJSONObject(0).getString("body"))
        val imported = rows.getJSONObject(1)
        assertEquals("書きかけの原稿",imported.getString("body"))
        assertFalse(imported.has("message_metadata"))
        imported.put("body","編集後")
        val retry = appendGuestRows(saved,"drafts",listOf(record)).getJSONArray("drafts")
        assertEquals(2,retry.length())
        assertEquals("編集後",retry.getJSONObject(1).getString("body"))
    }

    @Test fun hideImportUntilAnonymousStateIsCertain() {
        val guest = Connection(restoring=false,busy=false)
        assertTrue(guestRestoreAllowed(guest))
        assertFalse(guestRestoreAllowed(guest.copy(requiresSignIn=true)))
        assertFalse(guestRestoreAllowed(guest.copy(resumeAccount=true)))
        assertFalse(guestRestoreAllowed(guest.copy(checkAccount=true)))
        assertFalse(guestRestoreAllowed(guest.copy(portal=GatewayStatus(reauthorize=true))))
    }

    @Test fun anonymousSchedulePreservesWallClockAndCalendarRange() {
        val row = task().put("start_at", "2026-12-10T23:30:00")
            .put("end_at", "2026-12-12T00:15:00").put("all_day", 0)
        val item = JSONObject(requireNotNull(anonymousTask(row)).content)
        val schedule = GuestSchedule.read(item)
        assertEquals("2026-12-10 23:30", schedule.from)
        assertEquals("2026-12-12 00:15", schedule.to)
        assertFalse(schedule.allDay)
        assertTrue(schedule.includes(java.time.LocalDate.of(2026,12,11)))
        assertFalse(schedule.includes(java.time.LocalDate.of(2026,12,13)))
        assertEquals(schedule, GuestSchedule.read(schedule.put(JSONObject())))
        assertFalse(requireNotNull(GuestSchedule.parse("2026-12-10 10:30","2026-12-10 09:30",false)).valid())
    }

    @Test fun oldGuestDueOnlyRowsStillReadAndAllDayDoesNotShiftAcrossDates() {
        val before = GuestSchedule.read(JSONObject().put("due", "2026-12-12"))
        assertEquals("2026-12-12", before.to)
        assertTrue(before.allDay)
        assertEquals("", before.from)
        val row = task().put("start_at", "2026-08-31T00:00:00")
            .put("end_at", "2026-09-01T00:00:00").put("all_day", 1)
        val schedule = GuestSchedule.read(JSONObject(requireNotNull(anonymousTask(row)).content))
        assertTrue(schedule.allDay)
        assertEquals("2026-08-31", schedule.from)
        assertEquals("2026-09-01", schedule.to)
        assertNull(anonymousTask(row.put("start_at", "invalid")))
    }
}
