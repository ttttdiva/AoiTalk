package com.aoitalk.mobile.chat

import com.aoitalk.mobile.MobileClient
import kotlinx.coroutines.*

/** The words of an answer: no stage directions, images or markup in the caption and the voice. */
internal fun spoken(content: String): String {
    val text = content.replace(Regex("```[\\s\\S]*?```"), "")
        .replace(Regex("\\[GENERATED_IMAGE:[^\\]]*\\]", RegexOption.IGNORE_CASE), "")
        .replace(Regex("!\\[[^\\]]*\\]\\([^)]*\\)"), "").replace(Regex("\\[([^\\]]+)\\]\\([^)]*\\)"), "$1")
        .replace(Regex("\\*\\*([^*]+)\\*\\*"), "$1").replace(Regex("\\*[^*\\n]+\\*"), "")
        .replace(Regex("^[#>\\-\\s]+", RegexOption.MULTILINE), "").replace(Regex("\\n{2,}"), "\n").trim()
    return text.ifEmpty { content.replace("*", "").trim() }
}

/** Her answer to the message sent as `request`, once it is in the history. */
internal fun answerTo(lines: List<Line>, request: String): String? {
    val asked = lines.indexOfFirst { it.role == "user" && it.clientId == request }
    if (asked < 0) return null
    val reply = lines.drop(asked + 1).lastOrNull { it.role == "assistant" && it.text.isNotBlank() } ?: return null
    if (reply.failed) throw DeliveryError(reply.text)
    return spoken(reply.text)
}

/**
 * Talks through the conversation the room was opened from, so personality, memory and feelings
 * stay with the character engine. Cancelling also stops the answer that is still being written.
 */
internal suspend fun talk(client: MobileClient, session: String, text: String, r18: Boolean = false): String {
    val wire = ChatWire(client)
    val step = Pending.dispatch(wire.thread(session), text, companion = true, companionR18 = r18)
    val sent = wire.deliver(step, reconcile = false)
    sent.notice?.let { throw DeliveryError(it) }
    try {
        return withTimeoutOrNull(180_000) {
            var answer: String? = null
            while (answer == null) {
                delay(700)
                val state = wire.state(session)
                if (state.getBoolean("running")) continue
                answer = answerTo(wire.history(session), step.request)
                if (answer == null && state.optString("status") in setOf("failed", "error", "cancelled")) {
                    throw DeliveryError("返答を取得できませんでした。")
                }
            }
            answer
        } ?: throw DeliveryError("返答に時間がかかっています。")
    } catch (e: CancellationException) {
        withContext(NonCancellable) { try { wire.stop(session, sent.run) } catch (_: Exception) { /* It has ended already. */ } }
        throw e
    }
}

private val sentence = Regex("[^。！？!?\\n]+(?:[。！？!?]+|\\n|$)")
private val sentenceEnd = Regex("[。！？!?]$")

/** Sentences to say one by one, each with its own marks. */
internal fun sentences(text: String): List<String> =
    sentence.findAll(text).map { it.value.trim() }.filter { it.isNotEmpty() }.toList()

/** The sentences of an answer that is still being written. The last one waits until its end is
 * certain; an open stage direction holds back everything after it. */
internal fun finishedSentences(written: String, settled: Boolean = false): List<String> {
    if ("```" in written) return emptyList()
    val open = if (written.replace("**", "").count { it == '*' } % 2 == 1) written.lastIndexOf('*') else written.length
    val shown = written.take(open)
    val words = spoken(shown)
    // Only a stage direction so far: her words are still to come.
    if (shown.replace(Regex("\\*[^*\\n]+\\*"), "").isBlank() || '*' in words) return emptyList()
    val whole = sentenceEnd.containsMatchIn(words) && (settled || !sentenceEnd.containsMatchIn(written.trimEnd()))
    return sentences(words).let { if (whole) it else it.dropLast(1) }
}
