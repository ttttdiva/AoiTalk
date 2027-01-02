package com.aoitalk.mobile.docs

import com.aoitalk.mobile.*
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.runBlocking
import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test
import java.lang.reflect.Proxy
import kotlin.coroutines.Continuation
import kotlin.coroutines.intrinsics.COROUTINE_SUSPENDED

class LegacyPrivateTest {
    private val actor = newId()
    private val project = newId()
    private val task = newId()
    private val operation = newId()

    private fun createRow(table: String, id: String) = JSONObject()
        .put("op_id", operation).put("auth_scope", "auth:$actor").put("table_name", table)
        .put("action", "create").put("entity_id", id).put("retry_count", 0L).apply {
            listOf("base_updated_at", "base_payload", "conflict_payload", "last_error",
                "docs_scope_key", "blocked_reason", "v3_op_id", "v3_op_seq", "v3_sent_digest").forEach {
                put(it, JSONObject.NULL)
            }
        }

    @Test fun initialCreateMustHaveAnExactOwnerAndNoSyncEvidence() {
        val row = createRow("projects", project)
        assertTrue(initialCreate(row, actor, "projects", project))
        assertFalse(initialCreate(row, "other", "projects", project))
        assertFalse(initialCreate(row, actor, "tasks", project))
        assertFalse(initialCreate(row, actor, "projects", task))
        for (field in listOf("base_updated_at", "base_payload", "conflict_payload", "last_error",
                "docs_scope_key", "blocked_reason", "v3_op_id", "v3_op_seq", "v3_sent_digest")) {
            assertFalse(initialCreate(JSONObject(row.toString()).put(field, "used"), actor, "projects", project))
            assertFalse(initialCreate(JSONObject(row.toString()).apply { remove(field) }, actor, "projects", project))
        }
        assertFalse(initialCreate(row.put("retry_count", 1), actor, "projects", project))
    }

    @Test fun ownerlessLocalShapeIsNotAcceptedForSharedOrPreviouslyAssignedProjects() {
        val color = JSONObject().put("color", "#563997")
        val payload = JSONObject().put("name", "設計案").put("description", JSONObject.NULL)
            .put("space_id", JSONObject.NULL).put("is_completed", false).put("project_metadata", color)
        val row = JSONObject(payload.toString()).put("owner_id", JSONObject.NULL).put("slug", "")
            .put("is_participating", JSONObject.NULL).put("storage_used_mb", JSONObject.NULL)
            .put("is_completed", 0L).put("project_metadata", color.toString())
            .put("created_at", "time").put("updated_at", "time").put("deleted_at", JSONObject.NULL)
        assertTrue(privateProject(row, payload))
        for (key in listOf("owner_id", "slug", "space_id", "deleted_at", "is_participating", "name", "updated_at")) {
            assertFalse(privateProject(JSONObject(row.toString()).put(key, "server"), payload))
        }
        assertFalse(privateProject(row, payload.put("members", JSONArray().put("other"))))
    }

    @Test fun taskMustBeUnsharedAndMatchBothTheProjectAndLocalRow() {
        val payload = JSONObject().put("title", "下書き").put("description", "本文").put("project_id", project)
            .put("parent_task_id", JSONObject.NULL).put("source", "mobile")
            .put("assignee_ids", JSONArray()).put("tag_ids", JSONArray())
        val row = JSONObject(payload.toString()).put("created_by", JSONObject.NULL)
            .put("deleted_at", JSONObject.NULL).put("archived_at", JSONObject.NULL)
            .put("created_at", "time").put("updated_at", "time")
            .put("task_metadata", JSONObject().put("mobile_sync_status", "pending")
                .put("mobile_auto_close_on_due", false).put("mobile_cached_tags", JSONArray()).toString())
        assertTrue(privateTask(row, payload, project))
        assertFalse(privateTask(row, payload, "other"))
        for (key in listOf("created_by", "archived_at", "parent_task_id", "description", "task_metadata")) {
            assertFalse(privateTask(JSONObject(row.toString()).put(key, "server"), payload, project))
        }
        for (key in listOf("tag_ids", "assignee_ids")) {
            assertFalse(privateTask(row, JSONObject(payload.toString()).put(key, JSONArray().put("other")), project))
        }
    }

    @Test fun localConversationRequiresTheSamePrivateNonDeletedSession() {
        val row = JSONObject().put("id", task).put("user_id", actor).put("project_id", JSONObject.NULL)
            .put("deleted_at", JSONObject.NULL).put("is_group_chat", 0L)
            .put("session_metadata", JSONObject().put("local_only", true).toString())
        assertTrue(privateSession(row, actor, task))
        assertFalse(privateSession(row, "other", task))
        assertFalse(privateSession(row, actor, project))
        for (key in listOf("project_id", "is_group_chat", "deleted_at", "session_metadata")) {
            assertFalse(privateSession(JSONObject(row.toString()).put(key, "other"), actor, task))
        }
    }

    @Test fun serverDenialNeverBecomesAPrivateDraftAndTaskChecksBothIds() {
        val asked = mutableListOf<String>()
        var status = 404
        val client = Proxy.newProxyInstance(javaClass.classLoader, arrayOf(MobileClient::class.java)) { _, method, args ->
            when (method.name) {
                "getOnline" -> MutableStateFlow(true)
                "get" -> {
                    asked.add(args[0] as String)
                    assertEquals(false, args[2])
                    @Suppress("UNCHECKED_CAST")
                    val completion = args.last() as Continuation<JsonReply>
                    completion.resumeWith(Result.failure(RequestError(status)))
                    COROUTINE_SUSPENDED
                }
                else -> error(method.name)
            }
        } as MobileClient
        val claim = LegacyTarget(operation, "tasks", "create", task, project, null, project, privateCreate = true)
        runBlocking { client.verifyPrivateCreate(claim) }
        assertEquals(listOf("/api/tasks/$task", "/api/projects/$project"), asked)
        status = 403
        assertEquals(403, assertThrows(RequestError::class.java) {
            runBlocking { client.verifyPrivateCreate(claim) }
        }.status)
        assertEquals(3, asked.size)
        assertThrows(RequestError::class.java) {
            runBlocking { client.verifyPrivateCreate(claim.copy(privateCreate = false)) }
        }
    }
}
