package com.aoitalk.mobile.chat

import kotlinx.coroutines.*
import kotlinx.coroutines.flow.first
import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test

class ChatModeTest {
    private val sibyl = Character("project_manager", "シビュラ", "", type = ASSISTANT)
    private val hime = Character("hime", "鳴花ヒメ_U1", "", type = ROLEPLAY)
    private val aoi = Character("aoi", "葵", "", type = ASSISTANT)
    private val catalogue = listOf(sibyl, hime, aoi)

    private fun row(id: String, character: String) = JSONObject().put("id", id).put("title", id)
        .put("character_name", character).put("user_id", "u").put("last_activity", "2026-12-22T00:00:00Z")

    private fun page(vararg rows: JSONObject) = JSONObject().put("success", true)
        .put("conversations", JSONArray(rows.toList())).put("has_more", false)

    @Test fun modeIsRememberedPerUserAndDefaultsToAgent() = runBlocking {
        val client = SyntheticClient()
        assertEquals(ChatMode.AGENT, storedMode(client))
        saveMode(client, ChatMode.CHARACTER)
        assertEquals(ChatMode.CHARACTER, storedMode(client))
        // The key carries the user id.
        assertTrue(client.records.containsKey("chat.mode.v1.u"))
        client.records["chat.mode.v1.u"] = JSONObject().put("mode", "unknown").toString()
        assertEquals(ChatMode.AGENT, storedMode(client))
    }

    @Test fun characterTypeSplitsChoicesAndMatchesSlugBeforeName() {
        val parsed = Character.read(JSONObject().put("characters", JSONArray()
            .put(JSONObject().put("slug", "hime").put("name", "ヒメ").put("character_type", "roleplay"))
            .put(JSONObject().put("slug", "legacy").put("name", "旧"))))
        assertEquals(listOf(ROLEPLAY, ASSISTANT), parsed.map { it.type })
        assertEquals(listOf("project_manager", "aoi"), catalogue.forMode(ChatMode.AGENT).map { it.slug })
        assertEquals(listOf("hime"), catalogue.forMode(ChatMode.CHARACTER).map { it.slug })
        // A slug match wins over another character whose display name is that slug.
        val confusing = listOf(Character("x", "hime", "", type = ASSISTANT), hime)
        assertEquals(hime, findCharacter(confusing, "hime"))
        assertEquals(hime, findCharacter(catalogue, "鳴花ヒメ_U1"))
        assertNull(findCharacter(catalogue, ""))
    }

    @Test fun threadModeComesFromItsListThenFromItsCharacter() {
        val thread = Thread("s", "会話", "hime", "u")
        assertEquals(ChatMode.CHARACTER, modeOf(thread, catalogue))
        assertEquals(ChatMode.AGENT, modeOf(thread.copy(character = "deleted"), catalogue))
        assertEquals(ChatMode.AGENT, modeOf(thread.copy(mode = ChatMode.AGENT), catalogue))
        // Only the device index stores the mode.
        val stored = Thread.decode(thread.copy(mode = ChatMode.CHARACTER, local = true).json(), true)
        assertEquals(ChatMode.CHARACTER, stored.mode)
        assertNull(Thread.decode(thread.copy(mode = ChatMode.CHARACTER).json()).mode)
    }

    @Test fun newDraftCharacterIsFittedToItsMode() {
        assertEquals("hime", fittingCharacter("project_manager", ChatMode.CHARACTER, catalogue, null, null))
        assertNull(fittingCharacter("hime", ChatMode.CHARACTER, catalogue, null, null))
        // Agent mode drafts stay character-free (empty string).
        assertEquals("", fittingCharacter("hime", ChatMode.AGENT, catalogue, null, null))
        assertEquals("", fittingCharacter("hime", ChatMode.AGENT, catalogue, null, "aoi"))
        assertNull(fittingCharacter("", ChatMode.AGENT, catalogue, null, null))
        // No roleplay character: nothing to switch to.
        assertNull(fittingCharacter("project_manager", ChatMode.CHARACTER, listOf(sibyl), null, null))
        assertEquals("hime", resolveCharacter(null, null, catalogue.forMode(ChatMode.CHARACTER).map { it.slug }))
    }

    @Test fun listUsesModeQueryAndKeepsTheOtherModeCached() = runBlocking {
        val client = SyntheticClient()
        val queries = mutableListOf<Map<String, String>>()
        client.read = { path, query ->
            assertEquals("/api/conversations", path)
            queries.add(query)
            if (query["mode"] == "character") page(row("rp1", "hime")) else page(row("a1", "project_manager"))
        }
        client.online.value = true
        val archive = Archive(client, this, ChatOutbox(client, this, false) {}) {}
        archive.initialize()
        archive.refresh(force = true)
        withTimeout(3000) { archive.index.first { !it.busy && it.threads.isNotEmpty() } }
        assertEquals("agent", queries.last()["mode"])
        assertEquals(listOf("a1"), archive.index.value.visibleThreads.map { it.id })

        archive.setMode(ChatMode.CHARACTER)
        withTimeout(3000) { archive.index.first { !it.busy && it.threads.any { row -> row.id == "rp1" } } }
        assertEquals("character", queries.last()["mode"])
        // The agent conversation stays in the device index but not in the character list.
        assertEquals(setOf("a1", "rp1"), archive.index.value.threads.map { it.id }.toSet())
        assertEquals(listOf("rp1"), archive.index.value.visibleThreads.map { it.id })

        // A character conversation missing from a complete character snapshot is removed;
        // the agent row is untouched.
        client.read = { _, query -> queries.add(query); page() }
        archive.refresh(force = true)
        withTimeout(3000) { archive.index.first { !it.busy && it.threads.none { row -> row.id == "rp1" } } }
        assertEquals(listOf("a1"), archive.index.value.threads.map { it.id })
        assertEquals(ChatMode.AGENT, archive.index.value.threads.single().mode)
        coroutineContext.job.children.toList().joinAll()
    }

    @Test fun inboxReadsBothModesAfterASingleModeRefreshAndKeepsItsSelection() = runBlocking {
        val client = SyntheticClient()
        val agent = row("a1", "project_manager").put("snippet", "最後の発言")
        val character = row("rp1", "hime")
        val unavailable = row("bad", "").put("unavailable", true)
        val job = row("job", "").put("context", JSONObject().put("surface", "chat"))
        client.read = { _, query ->
            if (query.containsKey("mode")) page(character) else page(agent, character, unavailable, job)
        }
        val archive = Archive(client, this, ChatOutbox(client, this, false) {}) {}
        archive.setMode(ChatMode.CHARACTER)
        archive.initialize()
        archive.refresh()
        withTimeout(3000) { archive.index.first { !it.busy } }
        archive.refresh("", allModes = true)
        val inbox = withTimeout(3000) { archive.index.first { !it.busy } }
        assertEquals(ChatMode.CHARACTER, inbox.mode)
        val rows = inbox.threads.associateBy { it.id }
        assertEquals(setOf("a1", "rp1", "bad"), rows.keys)
        assertEquals("最後の発言", rows.getValue("a1").preview)
        assertEquals("", rows.getValue("rp1").preview)
        assertEquals(ChatMode.CHARACTER, inbox.modeOf(rows.getValue("rp1")))
        assertTrue(rows.getValue("bad").unavailable)
        val reopened = Archive(client, this, ChatOutbox(client, this, false) {}) {}
        reopened.initialize()
        assertEquals(inbox.threads, reopened.index.value.threads)
    }

    @Test fun inboxSearchIncludesLocalAndRemoteResultsAndClearsWithoutChangingMode() = runBlocking {
        val client = SyntheticClient()
        client.read = { path, query ->
            assertFalse(query.containsKey("mode"))
            if (path == "/api/conversations/search")
                JSONObject().put("results", JSONArray().put(JSONObject().put("session_id", "remote").put("snippet", "旅")))
            else page()
        }
        val archive = Archive(client, this, ChatOutbox(client, this, false) {}) {}
        archive.initialize()
        val thread = Thread("local", "旅の会話", "hime", "u", local = true, count = 1, mode = ChatMode.CHARACTER)
        archive.remember(thread, listOf(Line("1", "user", "行き先", ""), Line("2", "assistant", "次の駅", ""),
            Line("3", "system", "内部記録", "")))
        archive.remember(thread.copy(pinned = true))
        assertEquals("次の駅", archive.index.value.threads.single().preview)
        archive.refresh("", allModes = true)
        withTimeout(3000) { archive.index.first { !it.busy } }
        archive.refresh("旅", allModes = true)
        val result = withTimeout(3000) { archive.index.first { !it.busy } }
        assertEquals(setOf("local", "remote"), result.matches.orEmpty().map { it.sessionId }.toSet())
        archive.refresh("", allModes = true)
        val restored = withTimeout(3000) { archive.index.first { !it.busy } }
        assertNull(restored.matches)
        assertEquals("", restored.query)
        assertEquals(ChatMode.AGENT, restored.mode)
    }

    @Test fun aServerWithoutTheModeFilterIsSplitByCharacterType() = runBlocking {
        val client = SyntheticClient()
        client.records["chat.characters"] = JSONObject().put("characters", JSONArray()
            .put(JSONObject().put("slug", "project_manager").put("name", "シビュラ").put("character_type", "assistant"))
            .put(JSONObject().put("slug", "hime").put("name", "ヒメ").put("character_type", "roleplay"))).toString()
        // The older server ignores the mode query and returns everything.
        client.read = { _, _ -> page(row("a1", "project_manager"), row("rp1", "hime"), row("legacy", "削除済み")) }
        val archive = Archive(client, this, ChatOutbox(client, this, false) {}) {}
        archive.setMode(ChatMode.CHARACTER)
        archive.initialize()
        archive.refresh(force = true)
        withTimeout(3000) { archive.index.first { !it.busy && it.threads.isNotEmpty() } }
        assertEquals(listOf("rp1"), archive.index.value.visibleThreads.map { it.id })
        archive.setMode(ChatMode.AGENT)
        withTimeout(3000) { archive.index.first { !it.busy && it.mode == ChatMode.AGENT } }
        assertEquals(setOf("a1", "legacy"), archive.index.value.visibleThreads.map { it.id }.toSet())
        assertEquals(3, archive.index.value.threads.size)
        coroutineContext.job.children.toList().joinAll()
    }

    @Test fun searchUsesModeQueryAndLocalMatchesStayInTheirMode() = runBlocking {
        val client = SyntheticClient()
        var searched: Map<String, String>? = null
        client.read = { path, query ->
            assertEquals("/api/conversations/search", path)
            searched = query
            JSONObject().put("results", JSONArray())
        }
        val archive = Archive(client, this, ChatOutbox(client, this, false) {}) {}
        // Chosen before the archive is ready, as Conversations does at startup.
        archive.setMode(ChatMode.CHARACTER)
        archive.initialize()
        assertEquals(ChatMode.CHARACTER, archive.index.value.mode)
        archive.remember(Thread("local-agent", "旅の計画", "project_manager", "u", local = true, count = 1, mode = ChatMode.AGENT))
        archive.remember(Thread("local-rp", "旅の計画", "hime", "u", local = true, count = 1, mode = ChatMode.CHARACTER))
        archive.refresh("旅")
        withTimeout(3000) { archive.index.first { !it.busy && it.matches != null && it.query == "旅" } }
        assertEquals("character", searched?.get("mode"))
        assertEquals(listOf("local-rp"), archive.index.value.matches?.map { it.sessionId })
        coroutineContext.job.children.toList().joinAll()
    }

    @Test fun eachModeKeepsItsOwnUnsentDraft() = runBlocking {
        val client = SyntheticClient()
        val archive = Archive(client, this, ChatOutbox(client, this, false) {}) {}
        archive.initialize()
        val agentDraft = Thread("d1", "", "project_manager", "u", local = true, mode = ChatMode.AGENT)
        val roleplayDraft = Thread("d2", "", "hime", "u", local = true, mode = ChatMode.CHARACTER)
        archive.saveUnsent(agentDraft)
        archive.saveUnsent(roleplayDraft)
        // The agent slot is the original key, so existing drafts keep working.
        assertTrue(client.records.containsKey(Archive.UNSENT_KEY))
        assertEquals("d1", archive.loadUnsent(ChatMode.AGENT)?.id)
        assertEquals("d2", archive.loadUnsent(ChatMode.CHARACTER)?.id)
        archive.clearUnsent("d2")
        assertNull(archive.loadUnsent(ChatMode.CHARACTER))
        assertEquals("d1", archive.loadUnsent(ChatMode.AGENT)?.id)
        coroutineContext.job.children.toList().joinAll()
    }

    @Test fun explicitSwitchRestoresBothDraftsWithoutPickingACharacter() = runBlocking {
        val client = SyntheticClient()
        val scope = CoroutineScope(coroutineContext + SupervisorJob())
        try {
            withTimeout(5000) {
                val chat = Conversations(client, scope)
                chat.archive.index.first { it.ready }
                chat.ensureDraft()
                val agent = chat.room.first { it?.unsent == true }!!
                chat.bind("assigned")
                chat.compose(agent.draft.copy(text = "仕事"))
                chat.switchMode(ChatMode.CHARACTER)
                val character = chat.room.first { it?.thread?.mode == ChatMode.CHARACTER }!!
                assertNull(character.thread.agentId)
                assertEquals(ChatMode.CHARACTER, chat.archive.index.value.mode)
                chat.compose(character.draft.copy(text = "雑談"))
                chat.openCompanion()
                chat.switchMode(ChatMode.AGENT)
                val restored = chat.room.first { it?.thread?.id == agent.thread.id }!!
                assertFalse(chat.companion.value)
                assertEquals("仕事", restored.draft.text)
                assertEquals("assigned", restored.thread.explicitAgent)
                chat.switchMode(ChatMode.CHARACTER)
                assertEquals("雑談", chat.room.first { it?.thread?.id == character.thread.id }!!.draft.text)
                assertEquals(ChatMode.CHARACTER, storedMode(client))
            }
        } finally { scope.coroutineContext.job.cancelAndJoin() }
    }

    @Test fun characterModeDraftHasNoProjectOrAgentAndSwitchingKeepsDrafts() = runBlocking {
        val client = SyntheticClient()
        client.projectId.value = "workspace-project"
        client.records["chat.characters"] = JSONObject().put("characters", JSONArray()
            .put(JSONObject().put("slug", "project_manager").put("name", "シビュラ").put("character_type", "assistant"))
            .put(JSONObject().put("slug", "hime").put("name", "ヒメ").put("character_type", "roleplay"))).toString()
        client.records[LastSelection.KEY] = LastSelection(agentId = "agent-1", hasAgent = true).json().toString()
        client.read = { path, _ ->
            when (path) {
                "/api/conversation-agents" -> JSONObject().put("success", true).put("agents", JSONArray())
                else -> error("unexpected GET $path")
            }
        }
        val scope = CoroutineScope(coroutineContext + SupervisorJob())
        try {
            withTimeout(5000) {
                val chat = Conversations(client, scope)
                chat.archive.index.first { it.ready }
                chat.ensureDraft()
                val agentRoom = chat.room.first { it?.unsent == true }!!
                assertEquals(ChatMode.AGENT, agentRoom.thread.mode)
                assertEquals("", agentRoom.thread.character)
                assertEquals("workspace-project", agentRoom.thread.projectId)
                chat.compose(agentRoom.draft.copy(text = "下書き"))

                chat.chooseCharacter("hime")
                val roleplay = chat.room.first { it?.unsent == true && it.thread.mode == ChatMode.CHARACTER }!!
                assertEquals("hime", roleplay.thread.character)
                assertNull(roleplay.thread.projectId)
                assertNull(roleplay.thread.agentId)
                assertNotEquals(agentRoom.thread.id, roleplay.thread.id)
                delay(100)
                assertEquals("character", client.records["chat.mode.v1.u"]?.let(::JSONObject)?.getString("mode"))

                chat.chooseCharacter("project_manager")
                val back = chat.room.first { it?.thread?.id == agentRoom.thread.id }!!
                assertEquals("下書き", back.draft.text)
                assertEquals(ChatMode.AGENT, chat.mode.value)
            }
        } finally { scope.coroutineContext.job.cancelAndJoin() }
    }

    @Test fun onlyHerIndividualRoleplayConversationOpensInHerRoom() {
        val hers = Thread("s", "会話", "meika_hime", "u")
        val hime = Character("meika_hime", "鳴花ヒメ", "", type = ROLEPLAY)
        val cast = listOf(hime, Character("zundamon", "ずんだもん", "", type = ROLEPLAY))
        assertTrue(opensInRoom(hers, cast))
        assertTrue(opensInRoom(hers.copy(character = hime.name), cast))
        assertFalse(opensInRoom(hers, cast, "found-message"))
        assertFalse(opensInRoom(hers.copy(mode = ChatMode.AGENT), cast))
        assertFalse(opensInRoom(hers.copy(group = true), cast))
        assertFalse(opensInRoom(hers.copy(character = "zundamon"), cast))
        assertFalse(opensInRoom(hers.copy(mode = ChatMode.CHARACTER), listOf(hime.copy(type = ASSISTANT))))
        assertFalse(opensInRoom(hers, emptyList()))
    }

    @Test fun roomMessageLeavesHiddenEditsAndAttachmentsInTheChatDraft() = runBlocking {
        val scope = CoroutineScope(coroutineContext + SupervisorJob())
        try {
            withTimeout(5000) {
                val chat = Conversations(SyntheticClient(), scope)
                chat.outbox.ready.first { it }
                chat.ensureDraft()
                chat.room.first { it?.unsent == true }
                val draft = Composer("編集途中", editId = "original",
                    model = ModelChoice("provider", "picked", "返信", emptyList(), null, false),
                    files = listOf(Attachment("資料", "file", null, 12L, false)))
                chat.compose(draft)
                chat.send("こんにちは", fromRoom = true)
                val sent = chat.outbox.pending.value.single { it.op == Action.DISPATCH }
                assertEquals("こんにちは", sent.content)
                assertFalse(sent.body.has("attachments"))
                assertFalse(sent.body.has("edit_message_id"))
                assertEquals(draft, chat.room.value?.draft)
            }
        } finally { scope.coroutineContext.job.cancelAndJoin() }
    }

    @Test fun directRoomMessageCanBeEditedAndResentAfterStopping() = runBlocking {
        val client = SyntheticClient()
        client.records["chat.characters"] = JSONObject().put("characters", JSONArray()
            .put(JSONObject().put("slug", "meika_hime").put("name", "鳴花ヒメ").put("character_type", ROLEPLAY))).toString()
        val scope = CoroutineScope(coroutineContext + SupervisorJob())
        val requests = mutableListOf<String>()
        val started = CompletableDeferred<Unit>()
        val chat = Conversations(client, scope) { _, _, _, lines ->
            requests.add(lines.last().text)
            if (requests.size == 1) {
                started.complete(Unit)
                awaitCancellation()
            }
            Line("a", "assistant", "回答", "")
        }
        try {
            withTimeout(5000) {
                chat.outbox.ready.first { it }
                val thread = Thread("direct", "会話", "meika_hime", "u", local = true, mode = ChatMode.CHARACTER)
                chat.archive.remember(thread)
                chat.archive.saveDraft(thread, Composer(direct = DirectDraft()))
                chat.open(thread.id)
                chat.companion.first { it }
                assertTrue(chat.room.value!!.direct)
                chat.compose(chat.room.value!!.draft.copy(text = "質問"))
                chat.send()
                started.await()
                chat.stop()
                val restored = chat.room.first { it?.state?.awaiting == false }!!
                assertEquals("質問", restored.draft.text)
                chat.compose(restored.draft.copy(text = "別の質問"))
                chat.send()
                chat.room.first { it?.lines?.lastOrNull()?.text == "回答" }
                assertEquals("", chat.room.value?.draft?.text)
                assertEquals(listOf("質問", "別の質問"), requests)
                assertTrue(chat.outbox.pending.value.isEmpty())
            }
        } finally { scope.coroutineContext.job.cancelAndJoin() }
    }

    @Test fun mixedHistoryOpenedBeforeTheCatalogueFollowsTheCharacterOnceItArrives() = runBlocking {
        val client = SyntheticClient()
        client.read = { path, _ ->
            when (path) {
                "/api/characters/manage" -> JSONObject().put("characters", JSONArray().put(
                    JSONObject().put("slug", "meika_hime").put("name", "鳴花ヒメ").put("character_type", ROLEPLAY)))
                "/api/conversations" -> page()
                else -> error("unexpected GET $path")
            }
        }
        val scope = CoroutineScope(coroutineContext + SupervisorJob())
        try {
            withTimeout(5000) {
                val chat = Conversations(client, scope)
                chat.archive.index.first { it.ready }
                chat.archive.remember(Thread("h", "会話", "meika_hime", "u", local = true))
                chat.open("h")
                chat.room.first { it?.loading == false }
                assertFalse(chat.companion.value)
                assertNull(chat.archive.index.value.threads.single().mode)
                chat.archive.loadCharacters()
                chat.companion.first { it }
                assertEquals(ChatMode.CHARACTER, chat.mode.value)
                assertEquals("h", chat.archive.index.value.visibleThreads.single().id)
            }
        } finally { scope.coroutineContext.job.cancelAndJoin() }
    }

    @Test fun openingFromHistoryEntersOnceAndSearchAlwaysShowsChat() = runBlocking {
        val client = SyntheticClient()
        client.records["chat.characters"] = JSONObject().put("characters", JSONArray()
            .put(JSONObject().put("slug", "meika_hime").put("name", "鳴花ヒメ").put("character_type", ROLEPLAY))
            .put(JSONObject().put("slug", "zundamon").put("name", "ずんだもん").put("character_type", ROLEPLAY))).toString()
        val scope = CoroutineScope(coroutineContext + SupervisorJob())
        try {
            withTimeout(5000) {
                val chat = Conversations(client, scope)
                chat.archive.index.first { it.ready }
                val hers = Thread("h", "会話", "meika_hime", "u", local = true, mode = ChatMode.CHARACTER)
                chat.archive.remember(hers)
                chat.archive.remember(hers.copy(id = "z", character = "zundamon"))
                chat.archive.remember(hers.copy(id = "a", mode = ChatMode.AGENT))
                fun assertClosed() = assertFalse(chat.companion.value)
                chat.open("h")
                chat.companion.first { it }
                chat.closeCompanion()
                chat.ensureDraft()
                assertClosed()
                chat.openCompanion()
                chat.open("h", "message")
                chat.room.first { it?.loading == false && it.focusMessage == "message" }
                assertClosed()
                for (id in listOf("z", "a")) {
                    chat.open("h")
                    chat.companion.first { it }
                    chat.open(id)
                    chat.room.first { it?.loading == false && it.thread.id == id }
                    assertClosed()
                }
            }
        } finally { scope.coroutineContext.job.cancelAndJoin() }
    }

    @Test fun aNewConversationFromHerRoomStaysThereAndIsWithHer() = runBlocking {
        val client = SyntheticClient()
        client.records["chat.mode.v1.u"] = JSONObject().put("mode", "character").toString()
        client.records["chat.characters"] = JSONObject().put("characters", JSONArray()
            .put(JSONObject().put("slug", "zundamon").put("name", "ずんだもん").put("character_type", "roleplay"))
            .put(JSONObject().put("slug", "meika_hime").put("name", "鳴花ヒメ").put("character_type", "roleplay"))).toString()
        val scope = CoroutineScope(coroutineContext + SupervisorJob())
        try {
            withTimeout(5000) {
                val chat = Conversations(client, scope)
                chat.archive.index.first { it.ready }
                chat.ensureDraft()
                assertEquals("zundamon", chat.room.first { it?.unsent == true }!!.thread.character)

                chat.openCompanion()
                val previousRoom = chat.roomEpoch
                chat.ensureDraft(forceNew = true)
                chat.room.first { it?.unsent == true && it.thread.character == "meika_hime" }
                assertNotEquals(previousRoom, chat.roomEpoch)
                assertTrue(chat.companion.value)
                chat.switchMode(ChatMode.AGENT)
                chat.room.first { it?.thread?.mode == ChatMode.AGENT }
                chat.switchMode(ChatMode.CHARACTER)
                assertFalse(chat.companion.value)
                chat.companion.first { it }
                assertEquals("meika_hime", chat.room.value?.thread?.character)
                chat.closeCompanion()
                chat.ensureDraft()
                assertFalse(chat.companion.value)
            }
        } finally { scope.coroutineContext.job.cancelAndJoin() }
    }

    @Test fun modelFlagReachesPinnedAndRegularChoicesAndDefaultsToFalse() {
        val parsed = Character.read(JSONObject().put("characters", JSONArray()
            .put(JSONObject().put("slug", "old").put("name", "旧").put("character_type", ROLEPLAY))
            .put(JSONObject().put("slug", "mei").put("name", "メイ").put("character_type", ROLEPLAY).put("has_model", true))
            .put(JSONObject().put("slug", "meika_hime").put("name", "鳴花ヒメ").put("character_type", ROLEPLAY).put("has_model", true))))
        assertEquals(listOf(true, false, true), characterChoices(parsed).map { it.hasModel })
    }

    @Test fun characterSelectorListsRoleplayOnlyAndAlwaysShowsTheCompanionFirst() {
        val meika = Character("meika_hime", "鳴花ヒメ_U1", "", type = ROLEPLAY)
        val general = Character("meika_hime_general", "鳴花ヒメ", "", type = ROLEPLAY)
        val zunda = Character("zundamon", "ずんだもん", "", type = ROLEPLAY)
        val choices = characterChoices(listOf(sibyl, zunda, general, meika))
        // Assistant characters are excluded from characterChoices; only roleplay characters appear.
        assertEquals(listOf("meika_hime", "zundamon", "meika_hime_general"), choices.map { it.id })
        assertEquals("鳴花ヒメ", choices[0].label)
        assertEquals(listOf("キャラクター", "キャラクター", "キャラクター"), choices.map { it.section })
        // Catalogue not loaded or failed: the bundled front model is still reachable.
        assertEquals(listOf(COMPANION_ROOM), characterChoices(emptyList()).map { it.id })
    }

    @Test fun aCatalogueSavedWithoutCharacterTypesIsIgnoredAndReadAgain() = runBlocking {
        val client = SyntheticClient()
        // The format written before the agent / character split.
        client.records["chat.characters"] = JSONObject().put("characters", JSONArray()
            .put(JSONObject().put("slug", "project_manager").put("name", "シビュラ"))
            .put(JSONObject().put("slug", "meika_hime").put("name", "鳴花ヒメ_U1"))).toString()
        var fail = true
        client.read = { path, _ ->
            assertEquals("/api/characters/manage", path)
            if (fail) throw java.io.IOException("server restarting")
            JSONObject().put("characters", JSONArray().put(JSONObject().put("slug", "meika_hime")
                .put("name", "鳴花ヒメ_U1").put("character_type", "roleplay")))
        }
        val scope = CoroutineScope(coroutineContext + SupervisorJob())
        try {
            val archive = Archive(client, scope, ChatOutbox(client, scope, false) {}) {}
            archive.initialize()
            assertEquals(emptyList<Character>(), archive.index.value.characters)
            // A failed read is visible and the next open of the selector reads again.
            archive.loadCharacters()
            withTimeout(3000) { archive.index.first { it.catalog == Catalog.FAILED } }
            fail = false
            archive.loadCharacters()
            val loaded = withTimeout(3000) { archive.index.first { it.catalog == Catalog.LOADED } }
            assertEquals(listOf("meika_hime"), loaded.characters.forMode(ChatMode.CHARACTER).map { it.slug })
            // Restoring the device copy afterwards keeps what the server returned.
            archive.initialize()
            assertEquals(listOf("meika_hime"), archive.index.value.characters.map { it.slug })
        } finally { scope.coroutineContext.job.cancelAndJoin() }
    }
}
