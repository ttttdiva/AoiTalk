package com.aoitalk.mobile.chat

import com.aoitalk.mobile.ProtocolError
import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test
import java.time.Instant

class ChatWireTest {
    @Test fun localModelsKeepWireIdentityAndShowEngineWithoutAnApiKey() {
        val catalog = JSONObject("""{"providers":[{"id":"openai_compatible_local",
            "settings":{"api_key_configured":false},"chat_models":[
            {"id":"q4","label":"Qwen4","server":"basalt","server_label":"Basalt","runtime_state":"stopped"},
            {"id":"missing","runtime_state":"not_installed"},
            {"id":"m","label":"Melody","server_label":"llama.cpp"}]}]}""")
        val (basalt, other) = ModelChoice.list(catalog).also { assertEquals(2, it.size) }
        assertEquals("ローカルLLM / Qwen4 (Basalt)", basalt.label)
        assertEquals("停止中", basalt.status)
        assertTrue(basalt.activate)
        assertEquals("起動中", basalt.copy(runtime = "starting").status)
        assertEquals("起動失敗", basalt.copy(runtime = "failed").status)
        assertEquals("q4", basalt.snapshot(null).getString("model"))
        assertEquals(2, basalt.snapshot(null).length())
        assertFalse(other.activate)
        assertEquals(listOf(other), matchingModels(listOf(basalt, other), null, "llama.cpp"))
        catalog.put("deployment", JSONObject().put("fixed", true).put("fixed_provider", LOCAL_LLM).put("fixed_model", "q4"))
        assertFalse(ModelChoice.list(catalog).single().activate)
    }

    private val seed = Thread("s", "会話", "project_manager", "user", projectId = "project")
    private val stamp = Instant.parse("2026-12-13T09:00:00Z")
    private fun line(id: String) = Line(id, "assistant", "返事", stamp.toString())

    @Test fun promotionMapsOnlyTheMarkedImplicitDefault() {
        val local = seed.copy(local = true)
        val marked = seed.copy(id = "new", agentId = "owner-default", implicit = true)
        val queued = Pending.dispatch(local, "先週の予定")
        assertTrue(queued.body.has("expected_agent_id"))
        assertTrue(queued.body.isNull("expected_agent_id"))
        val mapped = queued.promoted(marked)
        assertEquals("new", mapped.session)
        assertEquals("owner-default", mapped.body.getString("expected_agent_id"))
        assertNull(mapped.observed?.explicitAgent)
        assertEquals(queued.request, mapped.request)
        assertThrows(DeliveryError::class.java) { queued.promoted(marked.copy(implicit = false)) }
        assertThrows(DeliveryError::class.java) { queued.promoted(marked.copy(ownerId = "another")) }
        assertThrows(DeliveryError::class.java) { queued.promoted(marked.copy(projectId = "other")) }
    }

    @Test fun bodySnapshotRetainsGenerationAndOwner() {
        val model = JSONObject().put("provider", "service").put("model", "model")
            .put("reasoning_effort", "low").put("api_key", "not-a-wire-field")
        val turn = Pending.dispatch(seed.copy(agentId = "a"), "本文", model)
        model.put("model", "later")
        val recovered = Pending.decode(turn.copy(state = Delivery.SENDING).json())
        assertEquals(Delivery.UNCERTAIN, recovered.state)
        assertEquals(turn.request, recovered.body.getString("client_message_id"))
        assertEquals("model", recovered.body.getJSONObject("response_model").getString("model"))
        assertEquals("a", recovered.body.getString("expected_agent_id"))
        assertFalse(recovered.json().toString().contains("not-a-wire-field"))
    }

    @Test fun uploadedFilesKeepOnlyVerifiedOwnerOrProjectReferences() {
        val personal = Attachment("a.txt", "_users/user_user/attachments/a.txt", "text/plain", 5, false)
        val solo = seed.copy(projectId = null)
        val delivered = Pending.dispatch(solo, "添付", attachments = listOf(personal)).body
        assertEquals(personal.path, delivered.getJSONArray("attachments").getJSONObject(0).getString("path"))
        assertTrue(delivered.getString("attachment_context").contains("user_user/attachments/a.txt"))
        assertThrows(DeliveryError::class.java) { personal.dispatch("foreign", null) }
        assertThrows(DeliveryError::class.java) { personal.dispatch("user", "project") }
        val project = personal.copy(project = true, path = "notes/a.txt")
        val shared = project.dispatch("user", "project")
        assertEquals("notes/a.txt", shared.getString("project_relative_path"))
        assertEquals("_projects/project_project/notes/a.txt", shared.getString("path"))
        assertThrows(DeliveryError::class.java) { project.copy(path = "../a.txt").dispatch("user", "project") }
        assertThrows(DeliveryError::class.java) { project.copy(size = -1).dispatch("user", "project") }
        val large = 5L * 1024 * 1024 * 1024
        val files = listOf(personal.copy(size = large), personal.copy(size = large + 1))
        val pending = Pending.dispatch(solo, "", attachments = files)
        assertEquals(files, Pending.decode(pending.json()).line().attachments)
        assertEquals(large, project.copy(size = large).dispatch("user", "project").getLong("size"))
    }

    @Test fun historyAndImportRequireCompleteSupportedBranch() {
        val local = seed.copy(local = true)
        val user = line("u").copy(role = "user")
        val answer = line("a").copy(parent = "u")
        val history = requireEntireBranch(listOf(user, answer))
        val queue = Pending.promotion(local, history)
        assertEquals(listOf(Action.PROMOTE, Action.IMPORT, Action.IMPORT, Action.TITLE, Action.VERIFY_IMPORT), queue.map { it.op })
        assertEquals("assistant", queue[2].body.opt("role"))
        assertTrue(queue.none { it.op == Action.DISPATCH })
        val remote = history.map { it.copy(clientId = it.id, id = id(), senderId = "user") }
        confirmImport(history, remote, "user")
        assertThrows(DeliveryError::class.java) { confirmImport(history, remote.take(1), "user") }
        assertThrows(DeliveryError::class.java) { confirmImport(history, remote, "other") }
        assertThrows(DeliveryError::class.java) { requireEntireBranch(listOf(answer)) }
        assertThrows(DeliveryError::class.java) { requireEntireBranch(emptyList()) }
        assertThrows(DeliveryError::class.java) { Pending.promotion(local.copy(group = true), history) }
        assertThrows(DeliveryError::class.java) {
            Pending.promotion(local, listOf(user.copy(attachments = listOf(Attachment("写真", null, null, null, false)))))
        }
        assertThrows(DeliveryError::class.java) { Pending.promotion(local, listOf(user.copy(role = "system"))) }
    }

    @Test fun firstSendPromotionSuppressesGreetingAndAppliesDraftTitle() {
        val draft = seed.copy(local = true, title = "下書きの題名", projectId = null)
        val queue = Pending.promotion(draft, emptyList())
        assertEquals(listOf(Action.PROMOTE, Action.TITLE), queue.map { it.op })
        assertEquals(false, queue[0].body.opt("initial_greeting"))
        assertEquals("下書きの題名", queue[1].body.getString("title"))
        // Syncing an existing local history keeps the greeting behaviour.
        val history = listOf(line("u").copy(role = "user"))
        assertFalse(Pending.promotion(draft, history).first().body.has("initial_greeting"))
    }

    @Test fun crossThreadRowsAndForeignPermissionsAreRejected() {
        assertThrows(ProtocolError::class.java) { Line.decode(line("m").json().put("session_id", "other"), "s") }
        val data = JSONObject().put("request_id", "r").put("session_id", "s").put("tool_name", "test")
            .put("expires_at", stamp.plusSeconds(5).toString()).put("scope_options", JSONArray(listOf("once")))
        val event = JSONObject().put("type", "external_llm_permission_request").put("data", data)
        assertNull(ApprovalRequest.parse(event, "other", stamp))
        val approval = requireNotNull(ApprovalRequest.parse(event, "s", stamp))
        assertNull(approval.answer(stamp, "other", true))
        assertNull(approval.answer(stamp.plusSeconds(5), "s", true))
        assertNull(approval.answer(stamp, "s", true, remember = true))
        assertEquals("once", approval.answer(stamp, "s", true)?.getJSONObject("data")?.opt("scope"))
        data.put("expires_at", "invalid")
        assertNull(ApprovalRequest.parse(event, "s", stamp))
    }

    @Test fun promptedDataRequiresCompleteBindingsAndEditedText() {
        val data = JSONObject().put("session_id", "s").put("request_id", "r").put("contract_version", 2)
            .put("original_payload", "original").put("candidate_payload", "masked")
            .put("destination", "target").put("transport", "worker").put("action", "search")
            .put("masking_status", "MASKING_APPLIED").put("redaction_findings", JSONArray()).put("review_nonce", "nonce")
        val event = JSONObject().put("type", "external_model_prompt_request").put("data", data)
        assertNull(ApprovalRequest.parse(event, "s", stamp))
        data.put("binding_digest", "digest")
        val approval = requireNotNull(ApprovalRequest.parse(event, "s", stamp))
        assertNull(approval.answer(stamp, "s", true, finalPayload = " "))
        val body = requireNotNull(approval.answer(stamp, "s", true, finalPayload = "approved edit")).getJSONObject("data")
        assertEquals("approved edit", body.getString("final_payload"))
        assertEquals("digest", body.getString("binding_digest"))
        assertFalse(body.toString().contains("original"))
        assertEquals("", approval.answer(stamp, "s", false)?.getJSONObject("data")?.opt("final_payload"))
    }

    @Test fun deskResultsDoNotSettleAnotherRequestOrWatchers() {
        val a = line("u1").copy(role = "user", clientId = "req1")
        val b = line("u2").copy(role = "user", clientId = "req2")
        val report = line("report").copy(kind = "report", replyTo = "req1")
        val result = line("result").copy(replyTo = "req1", actionId = "op")
        val receipt = line("receipt").copy(replyTo = "req1", pendingActions = listOf("op"))
        val other = line("second").copy(replyTo = "req2")
        assertEquals(2, waitingForDots(listOf(a, b, report, result)))
        assertEquals(1, waitingForDots(listOf(a, b, report, receipt, other)))
        assertEquals(0, waitingForDots(listOf(a, b, result, receipt, other)))
        assertEquals(listOf(a), mergeLine(listOf(a.copy(id = "temporary")), a))
    }

    @Test fun streamIsSessionScopedAndLateTerminalCannotRetireANewerRun() {
        fun event(type: String, run: String) = JSONObject().put("type", type).put("agent_run_id", run)
            .put("session_id", "s").put("content", "追加")
        val stream = Inference().started("old", "応答").retire().started("new", "応答")
        assertEquals(stream, stream.reduce("s", event("stream_end", "old")))
        assertEquals(stream, stream.reduce("other", event("stream_token", "new")))
        assertEquals("追加", stream.reduce("s", event("stream_token", "new")).stream)
        val retired = stream.reduce("s", event("stream_cancelled", "new"))
        assertFalse(retired.awaiting)
        assertEquals(retired, retired.reduce("s", event("stream_start", "new")))
    }

    @Test fun deploymentAndEmptyReasoningCapabilityAreAuthoritative() {
        val chosen = JSONObject().put("id", "model").put("reasoning_effort_options", JSONArray())
            .put("reasoning_effort_default", "high")
        val provider = JSONObject().put("id", "provider").put("chat_models",
            JSONArray().put(chosen).put(JSONObject().put("id", "another")))
        val deployment = JSONObject().put("fixed", true).put("effective_provider", "provider").put("effective_model", "model")
        val catalog = JSONObject().put("providers", JSONArray().put(provider)).put("deployment", deployment)
        val candidate = ModelChoice.list(catalog).single()
        assertTrue(candidate.current)
        assertFalse(candidate.snapshot("high").has("reasoning_effort"))
        deployment.put("allowed_provider_ids", JSONArray())
        assertTrue(ModelChoice.list(catalog).isEmpty())
    }

    @Test fun offlineSearchFollowsHistoryStatusAndDoesNotRepeatServerHits() {
        val all = (0..70).map { SearchMatch.from(seed.copy(id = "$it", status = if (it < 5) "ready" else "idle")) }
        assertEquals(50, mergeSearch(all, emptyList(), "all").size)
        assertEquals(5, mergeSearch(all, all.take(1), "ready").size)
        assertTrue(mergeSearch(all, emptyList(), "needs_attention").isEmpty())
    }

    @Test fun voiceSilenceAndShortClicksNeverBecomeMessages() {
        val silence = VoiceGate()
        repeat(39) { assertNull(silence.observe(250, 0)) }
        assertEquals(false, silence.observe(250, 0))
        val tap = VoiceGate()
        tap.observe(250, 900)
        assertFalse(tap.heardSpeech())
        val voice = VoiceGate()
        repeat(6) { voice.observe(50, 5000) }
        repeat(21) { assertNull(voice.observe(50, 0)) }
        assertEquals(true, voice.observe(50, 0))
        val chunks = speechParts("青い栞📖。続き", 4)
        assertEquals("青い栞📖。続き", chunks.joinToString(""))
        assertTrue(chunks.all { it.codePointCount(0, it.length) <= 4 })
    }

    @Test fun directEndpointAndTaskEvidenceAreConstrained() {
        assertThrows(DeliveryError::class.java) { Endpoint("http://example.test/api/chat/completions", "a", false).address() }
        assertThrows(DeliveryError::class.java) { Endpoint("https://u:p@example.test/chat/completions", "a", false).address() }
        assertThrows(DeliveryError::class.java) { Endpoint("https://example.test/chat/completions?key=test", "a", false).address() }
        val one = JSONObject().put("project_id", "p").put("title", "visible").put("status", "todo")
        val other = JSONObject().put("project_id", "q").put("title", "private").put("status", "todo")
        val body = DirectReply.taskNote(listOf(one, other), "p", "s")
        assertTrue(body.contains("visible"))
        assertFalse(body.contains("private"))
        assertTrue(DirectReply.taskNote(null, "p", null).contains("読み取れません"))
        assertTrue(DirectReply.taskNote(emptyList(), "p", null).contains("未取得"))
    }

    @Test fun modelPickerUsesProviderAndIdEvenWithDuplicateDisplayNames() {
        val a = ModelChoice("alpha", "alpha-1", "同名 / 通常", emptyList(), null, false)
        val b = a.copy(provider = "beta", model = "beta-1")
        val many = (1..90).map { b.copy(model = "id-$it") }
        val models = listOf(a,b) + many
        assertEquals(listOf(b), matchingModels(models, "beta", "通常　BETA-1"))
        assertEquals(listOf(a), matchingModels(models, null, "ALPHA"))
        assertEquals(91, matchingModels(models, "beta", "").size)
        assertEquals(many.last(), matchingModels(models, null, "ID-90").single())
    }

    @Test fun attachmentPositionsSurviveHistoryAndImageOnlyTurnsCanBeRetried() {
        val raw = JSONObject("""{"id":"photo","role":"user","content":"","metadata":{"attachments":[
            {},{"path":"folder/景色.JPG"},{"name":"貼り付け","mime_type":"image/png"}]}}""")
        val turn = Line.decode(raw, "s")
        val files = Line.decode(turn.json(), "s").attachments
        assertEquals(3, files.size)
        assertEquals("景色.JPG", files[1].name)
        assertTrue(isAttachmentImage(files[1].name, files[1].type))
        assertTrue(isAttachmentImage(files[2].name, files[2].type))
        assertFalse(isAttachmentImage("説明.pdf", "application/pdf"))
        val failed = line("failed").copy(parent = turn.id, failed = true)
        assertEquals(turn, retryTargetUserMessage(listOf(turn, failed), failed.id))
    }
}
