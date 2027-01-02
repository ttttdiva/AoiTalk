package com.aoitalk.mobile.chat

import com.aoitalk.mobile.JsonReply
import com.aoitalk.mobile.MobileClient
import kotlinx.coroutines.runBlocking
import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test

class ComposerMentionsTest {
    @Test fun typedChatSearchInsertsOlderSessionAndKeepsOtherCommandsSeparate() = runBlocking {
        fun row(id: String, title: String, project: String = "p") = JSONObject()
            .put("id", id).put("title", title).put("project_id", project)
        val history = (1..60).map { row("s$it", if (it <= 50) "近況$it" else "旧設計$it") }
        val paths = mutableListOf<String>()
        val client = object : MobileClient by SyntheticClient() {
            override suspend fun get(path: String, query: Map<String, String>, cache: Boolean): JsonReply {
                paths += path
                return when (path) {
                    "/api/conversations" -> {
                        assertEquals(mapOf("limit" to "50", "offset" to "0", "project_id" to "p"), query)
                        JsonReply(JSONObject().put("conversations", JSONArray(history.take(50))))
                    }
                    "/api/conversations/search" -> {
                        assertEquals(mapOf("limit" to "50", "q" to "旧設計", "project_id" to "p"), query)
                        val hits = JSONArray()
                            .put(row("message:1", "旧設計 現在").put("session_id", "s1"))
                            .put(row("session:x", "旧設計 別案件", "other").put("session_id", "x"))
                            .put(row("message:2", "近況2").put("session_id", "s2").put("snippet", "旧設計"))
                            .put(row("message:3", "旧設計51").put("session_id", "s51"))
                        history.filter { it.getString("title").contains(query.getValue("q")) }.forEach {
                            val id = it.getString("id")
                            hits.put(row("session:$id", it.getString("title")).put("session_id", id))
                        }
                        JsonReply(JSONObject().put("results", hits))
                    }
                    "/api/tasks" -> JsonReply(JSONArray().put(row("t", "設計作業")))
                    "/api/docs/search" -> JsonReply(JSONObject().put("results", JSONArray().put(row("d", "設計書"))))
                    else -> error("unexpected GET $path")
                }
            }
        }
        suspend fun pick(text: String): String {
            val trigger = requireNotNull(slashReference(text, text.length))
            val result = searchMentions(client, requireNotNull(trigger.kind), trigger.query, "p", "s1")
            assertFalse(result.failed)
            if (text == "/chat 旧設計") assertEquals((51..58).map { "s$it" }, result.items.map { it.id })
            val (value, cursor) = insertMention(text, trigger, result.items.first())
            assertEquals(value.length, cursor)
            return value
        }
        assertEquals("@[[chat_session:s2:近況2]] ", pick("/chat "))
        assertEquals("@[[chat_session:s51:旧設計51]] ", pick("/chat 旧設計"))
        assertEquals("@[[task:t:設計作業]] ", pick("/task 設計"))
        assertEquals("[[node:d|設計書]] ", pick("/docs 設計"))
        assertEquals(ComposerCommand.TASKS, composerCommand("/tasks 設計"))
        assertNull(slashReference("/tasks 設計", "/tasks 設計".length))
        assertEquals(listOf("/api/conversations", "/api/conversations/search", "/api/tasks", "/api/docs/search"), paths)
    }

    @Test fun typedReferencesKeepJapaneseSpacesAndReplaceOnlyThroughCursor() {
        for ((token, kind) in referenceCommands) {
            val prefix = "前 $token 設計 見直し"
            val input = "$prefix 後"
            val trigger = slashReference(input, prefix.length)!!
            assertEquals(kind, trigger.kind)
            assertEquals("設計 見直し", trigger.query)
            val item = ComposerMention(kind, "id", "設計")
            assertEquals("前 ${item.canonicalToken()}  後", insertMention(input, trigger, item).first)
        }
        for (text in listOf("/tasks 確認", "/masking /chat 非公開", "https://example/docs 資料")) {
            assertNull(slashReference(text, text.length))
        }
    }

    @Test fun canonicalTokensMatchWebFormatForAllSixKinds() {
        assertEquals(
            "[[node:doc-1|設計メモ]]",
            ComposerMention(MentionKind.DOCS, "doc-1", "設計メモ").canonicalToken(),
        )
        val task = ComposerMention(MentionKind.TASK, "t-1", "確認")
        assertEquals("@[[task:t-1:確認]]", task.canonicalToken())
        assertEquals(task, ComposerMention.decode(task.json()))
        assertEquals(
            "@[[file:_users/user_1/a.txt:a.txt]]",
            ComposerMention(MentionKind.FILE, "_users/user_1/a.txt", "a.txt").canonicalToken(),
        )
        assertEquals(
            "@[[project:p-1:案件A]]",
            ComposerMention(MentionKind.PROJECT, "p-1", "案件A").canonicalToken(),
        )
        assertEquals(
            "@[[app:app-1:家計簿]]",
            ComposerMention(MentionKind.APP, "app-1", "家計簿").canonicalToken(),
        )
        assertEquals(
            "@[[chat_session:s-1:昨日の相談]]",
            ComposerMention(MentionKind.CHAT_SESSION, "s-1", "昨日の相談").canonicalToken(),
        )
    }

    @Test fun detectMentionTriggerWorksMidSentenceAndSuppressesMasking() {
        val mid = detectMentionTrigger("確認して @仕様 です", 8)
        assertNotNull(mid)
        assertEquals("仕様", mid!!.query)
        assertEquals(5, mid.start)
        assertEquals(8, mid.end)

        val afterPunct = detectMentionTrigger("よろしく、@doc", 9)
        assertNotNull(afterPunct)
        assertEquals("doc", afterPunct!!.query)

        assertNull(detectMentionTrigger("foo@example.com", 15))
        assertNull(detectMentionTrigger("/masking @秘密", 12))
    }

    @Test fun insertMentionReplacesOnlyTriggerAndRetainsNonDocs() {
        val text = "まず @仕 を確認"
        val trigger = requireNotNull(detectMentionTrigger(text, 5))
        val task = ComposerMention(MentionKind.TASK, "t-9", "仕様書")
        val doc = ComposerMention(MentionKind.DOCS, "d-9", "ガイド")

        val (afterTask, cursor) = insertMention(text, trigger, task)
        assertEquals("まず @[[task:t-9:仕様書]]  を確認", afterTask)
        assertEquals(3 + task.canonicalToken().length + 1, cursor)

        val retained = retainedMentions(afterTask + " " + doc.canonicalToken(), listOf(task, doc, task))
        assertEquals(listOf(task), retained)
        assertTrue(retainedMentions("/masking " + task.canonicalToken(), listOf(task)).isEmpty())
    }

    @Test fun matchMentionRowsFiltersByNfkcAndSkipsShortcuts() {
        val rows = listOf(
            JSONObject().put("id", "t-1").put("title", "ＡＢＣ仕様"),
            JSONObject().put("id", "t-2").put("title", "ショートカット").put("is_shortcut", true),
            JSONObject().put("id", "t-3").put("title", "無関係"),
        )
        val hits = matchMentionRows(rows, MentionKind.TASK, "abc")
        assertEquals(listOf(ComposerMention(MentionKind.TASK, "t-1", "ＡＢＣ仕様")), hits)
    }
}
