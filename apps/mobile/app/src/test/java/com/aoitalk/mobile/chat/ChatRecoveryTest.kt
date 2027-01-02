package com.aoitalk.mobile.chat

import com.aoitalk.mobile.RequestError
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancelAndJoin
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.job
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import kotlinx.coroutines.yield
import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test
import java.io.IOException

class ChatRecoveryTest {
    private val sampleThread = Thread("c1", "会話", "assistant", "u")
    private fun dto(thread: Thread) = JSONObject().put("session", thread.json())
    private fun dispatchReply(session: String, requestId: String, runId: String = "run-1") = JSONObject()
        .put("session_id", session)
        .put("client_message_id", requestId)
        .put("user_message_id", "srv-$requestId")
        .put("agent_run_id", runId)
        .put("queued", true)

    @Test fun inferenceReduceUpdatesStatusForThinkingAndReasoningTokens() {
        val active = Inference().started("run-1", "応答を生成中")
        val thinking = active.reduce(
            "s1",
            JSONObject().put("type", "thinking").put("session_id", "s1").put("agent_run_id", "run-1"),
        )
        assertTrue(thinking.awaiting)
        assertEquals("思考中", thinking.status)

        val reasoning = active.reduce(
            "s1",
            JSONObject().put("type", "reasoning_token").put("session_id", "s1").put("agent_run_id", "run-1"),
        )
        assertTrue(reasoning.awaiting)
        assertEquals("思考中", reasoning.status)

        // Ignored when not awaiting
        val idle = Inference()
        assertEquals(idle, idle.reduce("s1", JSONObject().put("type", "thinking").put("session_id", "s1")))
        assertEquals(idle, idle.reduce("s1", JSONObject().put("type", "reasoning_token").put("session_id", "s1")))
    }

    @Test fun inferenceReduceRetiresOnErrorEvents() {
        for (errorType in listOf("error", "stream_error", "generation_error")) {
            val active = Inference().started("run-1", "思考中")
            val retired = active.reduce(
                "s1",
                JSONObject().put("type", errorType).put("session_id", "s1").put("agent_run_id", "run-1"),
            )
            assertFalse("$errorType should retire awaiting state", retired.awaiting)
            assertTrue("$errorType should record run-1 as finished", "run-1" in retired.finished)
        }
    }

    @Test fun modelChoiceSnapshotPreservesEffortWhenEffortsEmptyAndValidatesWhenNonEmpty() {
        // Cache-restored / reloading ModelChoice with empty efforts keeps selected effort (e.g. xhigh)
        val cached = ModelChoice("openai", "gpt-5", "OpenAI / GPT-5", emptyList(), null, true)
        assertEquals("xhigh", cached.snapshot("xhigh").getString("reasoning_effort"))
        assertFalse(cached.snapshot(null).has("reasoning_effort"))

        // Empty efforts with preferred fallback
        val cachedWithDefault = ModelChoice("openai", "gpt-5", "OpenAI / GPT-5", emptyList(), "medium", true)
        assertEquals("xhigh", cachedWithDefault.snapshot("xhigh").getString("reasoning_effort"))
        assertEquals("medium", cachedWithDefault.snapshot(null).getString("reasoning_effort"))

        // Non-empty efforts accepts valid choice and falls back to preferred on invalid choice
        val loaded = ModelChoice("openai", "gpt-5", "OpenAI / GPT-5", listOf("low", "medium", "high"), "medium", true)
        assertEquals("high", loaded.snapshot("high").getString("reasoning_effort"))
        assertEquals("medium", loaded.snapshot("xhigh").getString("reasoning_effort"))
        assertEquals("medium", loaded.snapshot(null).getString("reasoning_effort"))

        // Authoritative non-reasoning model from catalog never emits reasoning_effort
        val nonReasoning = ModelChoice(
            "provider", "model", "Provider / Model", emptyList(), null, true, supportsReasoning = false,
        )
        assertFalse(nonReasoning.snapshot("xhigh").has("reasoning_effort"))
    }

    @Test fun retryTargetUserMessageFindsPrecedingOrParentUserTurn() {
        val u1 = Line("u1", "user", "最初の質問", "2026-12-27T01:00:00Z")
        val a1 = Line("a1", "assistant", "最初の回答", "2026-12-27T01:00:05Z", parent = "u1")
        val u2 = Line("u2", "user", "2番目の質問", "2026-12-27T01:01:00Z")
        val a2Failed = Line("a2", "assistant", "タイムアウトしました", "2026-12-27T01:01:30Z", parent = "u2", failed = true)

        assertEquals(u2, retryTargetUserMessage(listOf(u1, a1, u2, a2Failed), "a2"))
        // Without explicit parent, falls back to nearest preceding user message
        val a2NoParent = a2Failed.copy(parent = null)
        assertEquals(u2, retryTargetUserMessage(listOf(u1, a1, u2, a2NoParent), "a2"))
        // Non-failed assistant turn or user turn returns null
        assertNull(retryTargetUserMessage(listOf(u1, a1), "a1"))
        assertNull(retryTargetUserMessage(listOf(u1.copy(failed = true)), "u1"))
        // No preceding user message returns null
        assertNull(retryTargetUserMessage(listOf(a2Failed.copy(parent = null)), "a2"))
        // Unknown id returns null
        assertNull(retryTargetUserMessage(listOf(u1, a2Failed), "missing"))
    }

    @Test fun reconcileGenerationHandlesStatusChangeRaceSafely() {
        val before = Inference().started("run-1", "応答を生成中")
        val duringThinking = before.copy(status = "思考中")

        // Server reports running=false while WS updated status to "思考中": must retire run-1
        val retired = reconcileGeneration(before, duringThinking, serverRunning = false, serverRunId = null, serverMessage = null)
        assertFalse(retired.awaiting)
        assertTrue("run-1" in retired.finished)

        // Server reports running=false, but a newer run-2 already started locally: must NOT retire run-2
        val newerRun = before.retire().started("run-2", "応答を生成中")
        val keptNewer = reconcileGeneration(before, newerRun, serverRunning = false, serverRunId = null, serverMessage = null)
        assertTrue(keptNewer.awaiting)
        assertEquals("run-2", keptNewer.run)

        // Server reports running=true for run-1 after WS already finished run-1: must NOT resurrect run-1
        val finished = before.retire()
        val stayedIdle = reconcileGeneration(before, finished, serverRunning = true, serverRunId = "run-1", serverMessage = "応答を生成中")
        assertFalse(stayedIdle.awaiting)

        // Server reports running=true for run-1 while WS already started newer run-2: keep run-2
        val keptRun2 = reconcileGeneration(before, newerRun, serverRunning = true, serverRunId = "run-1", serverMessage = "応答を生成中")
        assertEquals("run-2", keptRun2.run)

        // Server reports running=true for run-1 while local was awaiting without run id and status changed
        val untaggedBefore = Inference().started(null, "応答を待機中")
        val untaggedThinking = untaggedBefore.copy(status = "思考中")
        val bound = reconcileGeneration(untaggedBefore, untaggedThinking, serverRunning = true, serverRunId = "run-1", serverMessage = "処理中")
        assertTrue(bound.awaiting)
        assertEquals("run-1", bound.run)
        assertEquals("処理中", bound.status)
    }

    @Test fun retryFailedResendsPrecedingUserMessageAndPreventsDuplicateSend() = runBlocking {
        val client = SyntheticClient()
        val scope = CoroutineScope(coroutineContext + SupervisorJob())
        val socketEvents = MutableSharedFlow<JSONObject>(extraBufferCapacity = 8)
        client.socket = { socketEvents }
        val u1 = Line("u1", "user", "再送してほしい質問", "2026-12-27T01:00:00Z", senderId = "u")
        val a1Failed = Line("a1", "assistant", "エラー詳細", "2026-12-27T01:00:10Z", parent = "u1", failed = true)
        val dispatches = mutableListOf<String>()

        client.read = { path, _ ->
            when (path) {
                "/api/conversations/c1" -> dto(sampleThread)
                "/api/conversations/c1/messages" -> JSONObject().put("messages", jsonList(listOf(u1.json(), a1Failed.json())))
                "/api/conversations/c1/generation/status" -> JSONObject().put("session_id", "c1").put("running", false)
                "/api/conversations/c1/mute" -> JSONObject().put("muted", false)
                else -> JSONObject().put("success", true).put("conversations", JSONArray()).put("characters", JSONArray())
            }
        }
        client.write = { method, path, body ->
            if (method == "POST" && path == "/api/conversations/c1/dispatch") {
                dispatches.add(body!!.getString("message"))
                dispatchReply("c1", body.getString("client_message_id"))
            } else {
                JSONObject().put("success", true)
            }
        }

        val chat = Conversations(client, scope)
        try {
            withTimeout(5000) {
                chat.outbox.ready.first { it }
                chat.foreground(true)
                chat.open("c1")
                chat.room.first { it?.thread?.id == "c1" && !it.loading && it.lines.size == 2 }

                chat.selectModel(Composer(model = ModelChoice("new", "replacement", "切替先", emptyList(), null, false)))
                // Tap retry twice rapidly while offline (first stages into outbox, second must be ignored)
                chat.retryFailed("a1")
                chat.retryFailed("a1")
                val pending = chat.outbox.pending.first { it.isNotEmpty() }
                assertEquals(1, pending.size)
                assertEquals("再送してほしい質問", pending.single().content)
                assertEquals("replacement", pending.single().body.getJSONObject("response_model").getString("model"))

                // Go online -> single dispatch
                client.online.value = true
                chat.outbox.pending.first { it.isEmpty() }
                assertEquals(listOf("再送してほしい質問"), dispatches)

                // While awaiting generation, retryFailed must not stage another send
                chat.room.first { it?.state?.awaiting == true }
                chat.retryFailed("a1")
                assertTrue(chat.outbox.pending.value.isEmpty())
                assertEquals(1, dispatches.size)
            }
        } finally {
            scope.coroutineContext.job.cancelAndJoin()
        }
    }

    @Test fun outboxTransientErrors503And429AndDisconnectRecoverWithoutDuplicateSend() = runBlocking {
        for (transientError in listOf<Exception>(IOException("connection reset"), RequestError(503), RequestError(429))) {
            val client = SyntheticClient()
            val completed = mutableListOf<Accepted>()
            val outbox = ChatOutbox(client, this, false) { completed.add(it) }
            val worker = launch { outbox.start() }
            var attempts = 0
            try {
                withTimeout(4000) {
                    outbox.ready.first { it }
                    val item = Pending.dispatch(sampleThread, "一時エラーのテスト")
                    client.read = { path, _ ->
                        when {
                            path.endsWith("/messages") -> JSONObject().put("messages", JSONArray())
                            else -> dto(sampleThread)
                        }
                    }
                    client.write = { method, path, body ->
                        assertEquals("POST", method)
                        assertEquals("/api/conversations/c1/dispatch", path)
                        attempts++
                        if (attempts == 1) throw transientError
                        dispatchReply("c1", body!!.getString("client_message_id"))
                    }

                    outbox.stage(listOf(item))
                    outbox.pending.first { it.singleOrNull()?.state == Delivery.QUEUED }
                    yield()
                    client.online.value = true

                    val uncertain = outbox.pending.first { it.singleOrNull()?.state == Delivery.UNCERTAIN }
                    assertEquals(item.request, uncertain.single().request)
                    assertEquals(1, attempts)

                    // Manual retry succeeds without duplicating client_message_id
                    outbox.retry(item.request)
                    outbox.pending.first { it.isEmpty() }
                    assertEquals(2, attempts)
                    assertEquals(item.request, completed.single().step.request)
                }
            } finally {
                worker.cancelAndJoin()
            }
        }
    }
}
