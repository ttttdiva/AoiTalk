package com.aoitalk.mobile.chat

import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test

class ComposerCommandTest {
    private val thread = Thread("s", "会話", "project_manager", "user", projectId = "project")

    @Test fun allFifteenBuiltInsHaveExpectedKindsAndCapabilities() {
        assertEquals(15, ComposerCommand.entries.size)
        assertEquals(15, builtInHints.size)
        assertEquals(listOf("/lean"), deskExtraHints.map { it.token })
        assertEquals(CommandKind.CAPABILITY, ComposerCommand.HELP.kind)
        assertEquals("aoitalk_help", ComposerCommand.HELP.capability)
        assertEquals(CommandKind.TOGGLE, ComposerCommand.PROJECT.kind)
        assertNull(ComposerCommand.PROJECT.capability)
        assertEquals(CommandKind.TOGGLE, ComposerCommand.RESEARCH.kind)
        assertNull(ComposerCommand.RESEARCH.capability)
        assertEquals(CommandKind.LITERAL, ComposerCommand.MASKING.kind)
    }

    @Test fun onlyExactLeadingBuiltInsRequireTools() {
        assertNull(composerCommand("この /search の意味は？"))
        assertNull(composerCommand("/searchable term"))
        assertNull(composerCommand("/custom something"))
        assertEquals(ComposerCommand.SEARCH, composerCommand("  /SEARCH\n調査項目"))
        assertEquals(ComposerCommand.INBOX, composerCommand("/inbox　内容"))
        assertEquals(ComposerCommand.HELP, composerCommand("/help"))
        assertEquals(ComposerCommand.PROJECT, composerCommand("/project"))
        assertEquals(ComposerCommand.RESEARCH, composerCommand("/research"))
        for (token in listOf("/masking", "/app", "/document", "/template", "/macro")) {
            val cmd = requireNotNull(composerCommand(token))
            val pending = Pending.dispatch(thread, "$token 原文", command = cmd)
            assertEquals("$token 原文", pending.content)
            assertFalse(pending.body.has("command_capabilities"))
            assertFalse(pending.body.has("tools_required"))
        }
    }

    @Test fun detectSlashPrefixHandlesCursorInsideLeadingTokenAndIgnoresAfterSpace() {
        assertEquals("/", detectSlashPrefix("/", 1))
        assertEquals("/sea", detectSlashPrefix("  /sea", 6))
        assertEquals("/search", detectSlashPrefix("/search 調査", 4))
        assertNull(detectSlashPrefix("/search 調査", 8))
        assertNull(detectSlashPrefix("途中 /search", 10))
        assertNull(detectSlashPrefix("/a/b", 4))
    }

    @Test fun requestedToolModelAndMentionsAreRecordedOnTheOriginalOutboxRequest() {
        val mention = ComposerMention(MentionKind.TASK, "t-1", "確認タスク")
        val request = Pending.dispatch(
            thread,
            "調査項目 ${mention.canonicalToken()}",
            model = JSONObject().put("provider", "test").put("model", "selected"),
            command = composerCommand("/search 調査項目"),
            includeProject = true,
            mentions = listOf(mention),
        )
        val recovered = Pending.decode(request.json())
        assertEquals(request.request, recovered.request)
        assertTrue(recovered.body.getBoolean("tools_required"))
        assertEquals(listOf("web_search"), recovered.body.strings("command_capabilities"))
        assertEquals("selected", recovered.body.getJSONObject("response_model").getString("model"))
        assertTrue(recovered.body.getBoolean("include_project_context"))
        assertEquals("project", recovered.body.getString("project_id"))
        val mentions = recovered.body.getJSONArray("mentions")
        assertEquals(1, mentions.length())
        assertEquals("task", mentions.getJSONObject(0).getString("type"))
        assertEquals("t-1", mentions.getJSONObject(0).getString("id"))
        assertFalse(Pending.dispatch(thread, "/search 音声の原文").body.has("command_capabilities"))
    }

    @Test fun skillCandidatesDoNotCollideWithBuiltInsExtraTokensOrAutomaticSkills() {
        fun entry(name: String, mode: String = "manual") = JSONObject().put("name", name).put("trigger_mode", mode)
        val items = listOf(
            entry("SEARCH"), entry("help"), entry("project"), entry("research"), entry("lean"),
            entry("a"), entry("/A"), entry("secret", "auto"), entry("weekly_report"),
            entry("masking"), entry("bad name"), entry("b"),
        )
        assertEquals(listOf("/a", "/b"), skillHints(items, extraTokens = setOf("/lean")).map { it.token })
    }
}
