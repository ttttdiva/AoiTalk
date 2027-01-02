package com.aoitalk.mobile.operations

import com.aoitalk.mobile.*
import com.aoitalk.mobile.work.ChatStart
import com.aoitalk.mobile.work.Made
import com.aoitalk.mobile.work.MadeList
import com.aoitalk.mobile.work.ChatList
import kotlinx.coroutines.runBlocking
import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test

class AppsShelfTest {
    @Test fun locationGuideLinksOnlyAvailableDestinations() {
        assertEquals(SettingPage.Advanced.ordinal + 1, SettingPage.Locations.ordinal)
        val changes = locationChanges(work = true)
        assertEquals(listOf("board", "dots/timeline", "work", "work", "dots/running", "today",
            "apps", "apps/characters", "dots/settings", "preferences/models/agents"), changes.map { workspaceRoute(it.route) })
        assertTrue(changes.filter { it.route.startsWith("dots/") }.all { requiresWork(it.route) })
        val characters = locationChanges(work = false).single()
        assertEquals("apps/characters", characters.route)
        val item = shelfItems(emptyList(), false, emptyMap(), "キャラクター", JSONObject()).single()
        assertEquals("characters", item.key)
        assertEquals("キャラクター", item.title)
        assertEquals("Apps › ${item.title}", characters.now)
    }

    @Test fun sectionsKeepTheirOrderAndWorkIsOptional() {
        assertEquals(listOf("一覧", "カレンダー", "プロジェクト", "レポート"), taskSections.values.toList())
        taskSections.keys.forEach { assertEquals("tasks", workspaceTab(it)) }
        assertEquals(listOf("項目", "記憶", "クリップ"), docSections.values.toList())
        assertEquals(listOf("ファイル", "写真"), fileSections(false).values.toList())
        assertEquals(listOf("ファイル", "写真", "作った物"), fileSections(true).values.toList())
        fileSections(true).keys.forEach { assertEquals("filer", workspaceTab(it)) }
        assertEquals("AoiDots", SettingPage.Models.label)
        assertFalse(SettingPage.entries.any { it.label in setOf("運用", "カンバン", "業務") })
    }

    @Test fun taskCanStartWithNoAdditionalTextAndKeepsItsIdentity() {
        val ref = workRef("task", "t", "買い物", "牛乳")
        val body = ChatStart(clientMessageId = "same-request", taskId = ref.taskId,
            projectId = "p", refs = listOf(ref)).json()
        assertEquals("same-request", body.getString("client_message_id"))
        assertEquals("t", body.getString("task_id"))
        assertEquals("p", body.getString("project_id"))
        assertEquals("買い物\n牛乳", body.getJSONArray("refs").getJSONObject(0).getString("quote"))
        assertFalse(body.has("conversation_id"))
    }

    @Test fun docReferencePreservesPointedContentAndBounds() {
        val ref = workRef("doc", "d", "題".repeat(500), "文".repeat(10000))
        assertEquals("d", ref.nodeId)
        assertNull(ref.taskId)
        assertEquals(300, ref.label.length)
        assertEquals(8000, ref.quote!!.length)
        assertEquals("無題", workRef("doc", "d", "", null).label)
    }

    @Test fun shelfUsesAuthorizedItemsAndStableKeysEvenWithDuplicateNames() {
        val apps = List(500) { ShelfItem("app/$it", "同じ名前", "記録") }
        val usage = JSONObject().put("app/499", 7).put("auto", 9)
        val shelf = shelfItems(apps, true, mapOf("auto" to "失敗 1件"), "", usage)
        assertEquals("auto", shelf.first().key)
        assertEquals("失敗 1件", shelf.first().status)
        assertEquals("app/499", shelf[1].key)
        assertEquals(shelf.size, shelf.map { it.key }.toSet().size)
        val limited = shelfItems(apps, false, emptyMap(), "", usage)
        assertFalse(limited.any { it.key in setOf("jobs", "auto") })
        assertEquals(500, shelfItems(apps, false, emptyMap(), " 同じ ", usage).size)
        assertEquals("repos", shelfItems(apps, false, emptyMap(), "ブランチ", usage).single().key)
        assertTrue(shelfItems(apps, true, emptyMap(), "該当なし", usage).isEmpty())
    }

    @Test fun failedAutomationsRemainVisible() {
        assertEquals("未登録", automationStatus(emptyList()))
        val failed = JSONObject().put("last_run", JSONObject().put("state", "failed"))
        assertEquals("失敗 1件", automationStatus(listOf(failed)))
    }

    @Test fun filterAndJumpUseChatAndMessageIdsInsteadOfNames() {
        val item = Made(JSONObject("""{"id":"a","chat_id":"room","chat_title":"同名","handle":"担当",
            "message_id":"m","kind":"file","key":"file","version":2,"title":"Test","at":"2026-10-01"}"""))
        assertTrue(madeMatches(item, "room", "担当", "test"))
        assertFalse(madeMatches(item, "other", "担当", ""))
        assertFalse(madeMatches(item, "", "別の担当", ""))
        assertEquals("work/room/m", item.destination())
        assertEquals("work/room", Made(JSONObject(item.json.toString()).apply { remove("message_id") }).destination())
    }

    @Test fun madeRowsContinueByIdWhenTimesMatch() = runBlocking {
        fun page(more: Boolean, vararg ids: String) = MadeList(JSONObject().put("more", more)
            .put("made", JSONArray(ids.map { id ->
                JSONObject().put("id", id).put("chat_id", "room").put("chat_title", "依頼")
                    .put("kind", "file").put("key", id).put("version", 1).put("title", id)
                    .put("at", "2026-12-30T00:00:00Z")
            })))
        val items = madeRows { before ->
            if (before == null) page(true, "c", "b") else {
                assertEquals("b", before)
                page(false, "a")
            }
        }
        assertEquals(listOf("c", "b", "a"), items.map { it.id })
    }

    @Test fun relatedChatsReadPastFirstPageAndStopOnStalledCursor() = runBlocking {
        fun page(first: Int, size: Int, more: Boolean) = ChatList(JSONObject().put("more", more)
            .put("chats", JSONArray(List(size) { index ->
                val id = (first + index).toString()
                JSONObject().put("id", id).put("card_id", id).put("title", "同名").put("status", "done")
                    .put("created_at", id).put("updated_at", "2026-12-30T00:00:00Z")
            })))
        val first = page(0, 300, true)
        val all = relatedRows { before ->
            if (before == null) first else {
                assertEquals("299", before)
                page(299, 201, false)
            }
        }
        assertEquals(500, all.size)
        assertEquals("499", all.last().id)
        val failure = runCatching { relatedRows { first } }.exceptionOrNull()
        assertTrue(failure is ProtocolError)
    }

    @Test fun postStatesShowReviewOnlyForDrafts() {
        val item = JSONObject().put("status", "draft").put("stock_status", "needs_review")
        assertEquals("確認待ち", postState(item))
        assertEquals("公開済み", postState(item.put("status", "published")))
    }
}
