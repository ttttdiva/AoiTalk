package com.aoitalk.mobile.notifications

import com.aoitalk.mobile.work.*
import kotlinx.coroutines.*
import kotlinx.coroutines.flow.first
import org.junit.Assert.*
import org.junit.Test

class DemoQuestionsTest {
    @Test fun notificationAndTodayShareOneAnswerAcrossReconnect() = runBlocking {
        val demo = DemoServer()
        val store = WorkStore(demo.client, this)
        val ask = store.api.today().asks.first { it.choices.isNotEmpty() }
        val questions = DemoQuestions(store)
        val queue = questions.queue
        demo.online.value = false
        val sender = launch { questions.run() }
        try {
            val choice = AskAnswer(ask.version, ask.choices.first().id)
            assertTrue(queue.submit(ask, choice))
            assertFalse(queue.submit(ask, choice))
            assertTrue(queue.cancel(ask))
            assertTrue(queue.submit(ask, AskAnswer(ask.version, text = "来週にします")))
            assertEquals(setOf(ask.id), queue.state.value.waiting)
            demo.online.value = true
            withTimeout(5_000) { queue.state.first { it.waiting.isEmpty() } }
            val sent = store.api.ask(ask.id)
            assertEquals(ask.version + 1, sent.version)
            assertEquals("来週にします", sent.answer)
            assertFalse(queue.submit(ask, choice))
            assertNull(queue.state.value.notice)
        } finally {
            sender.cancelAndJoin()
        }
    }
}
