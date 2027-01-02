package com.aoitalk.mobile.chat

import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class ReplySpeedTest {
    private fun line(role: String, time: String, tokens: Double? = null, kind: String = "message") =
        Line(id = role + time, role = role, text = "x", time = time, kind = kind, tokensPerSecond = tokens)

    @Test fun replyShowsTimeSinceRequestAndSpeed() {
        val asked = line("user", "2026-12-20T10:00:00Z")
        val answered = line("assistant", "2026-12-20T10:00:11.300Z", tokens = 174.62)
        assertEquals("11.3秒 · 174.6 tok/s", replySpeed(answered, asked))
    }

    @Test fun longRepliesUseMinutesAndMissingSpeedIsLeftOut() {
        val asked = line("user", "2026-12-20T10:00:00Z")
        assertEquals("2分5秒", replySpeed(line("assistant", "2026-12-20T10:02:05Z"), asked))
    }

    @Test fun onlyPlainRepliesGetAValue() {
        val asked = line("user", "2026-12-20T10:00:00Z")
        assertNull(replySpeed(asked, null))
        assertNull(replySpeed(line("assistant", "2026-12-20T10:00:05Z", kind = "report"), asked))
        assertNull(replySpeed(line("assistant", "2026-12-20T12:00:05Z"), asked))
        assertEquals("30.0 tok/s", replySpeed(line("assistant", "2026-12-20T10:00:05Z", tokens = 30.0), null))
    }

    @Test fun speedIsReadFromGenerationMetricsAndKeptLocally() {
        val wire = JSONObject().put("id", "m1").put("role", "assistant").put("content", "hi")
            .put("created_at", "2026-12-20T10:00:05Z")
            .put("metadata", JSONObject().put("generation_metrics", JSONObject().put("tokens_per_second", 52.5)))
        val decoded = Line.decode(wire, "s1")
        assertEquals(52.5, decoded.tokensPerSecond!!, 0.0)
        assertEquals(52.5, Line.decode(decoded.json(), "s1").tokensPerSecond!!, 0.0)
    }

    @Test fun characterUsesProfileNameOverManagementName() {
        val record = JSONObject().put("slug", "meika_hime").put("name", "鳴花ヒメ_U1")
            .put("shared_profile_snapshot", JSONObject().put("profile", JSONObject().put("name", "鳴花ヒメ")))
        val read = Character.read(JSONObject().put("characters", org.json.JSONArray().put(record)))
        assertEquals("鳴花ヒメ", read.single().display)
        assertEquals("鳴花ヒメ_U1", read.single().name)
    }

    @Test fun apiRepliesShowProviderTokensAndVisibleSpeed() {
        val wire = JSONObject().put("id", "m2").put("role", "assistant").put("content", "hi")
            .put("created_at", "2026-12-20T10:00:04.405Z")
            .put("metadata", JSONObject().put("cache_usage", JSONObject().put("input_tokens", 14174)
                .put("output_tokens", 231).put("reasoning_tokens", 151).put("output_includes_reasoning", 1)
                .put("duration_ms", 4405).put("ttft_ms", 3780)))
        val decoded = Line.decode(wire, "s1")
        assertEquals("4.4秒 · 入力 14.2k · 出力 231（推論 151） · 128.0 tok/s",
            replySpeed(decoded, line("user", "2026-12-20T10:00:00Z")))
        assertEquals(replySpeed(decoded, null), replySpeed(Line.decode(decoded.json(), "s1"), null))
    }

    @Test fun cliUsageWithoutTimingShowsTokensOnly() {
        val wire = JSONObject().put("id", "m3").put("role", "assistant").put("content", "hi")
            .put("created_at", "2026-12-20T10:00:05Z")
            .put("metadata", JSONObject().put("cache_usage", JSONObject().put("input_tokens", 500).put("output_tokens", 40)))
        assertEquals("入力 500 · 出力 40", replySpeed(Line.decode(wire, "s1"), null))
    }

    @Test fun geminiThoughtsStaySeparateFromOutput() {
        val wire = JSONObject().put("id", "m4").put("role", "assistant").put("content", "hi")
            .put("created_at", "2026-12-20T10:00:05Z")
            .put("metadata", JSONObject().put("cache_usage", JSONObject().put("input_tokens", 900)
                .put("output_tokens", 80).put("reasoning_tokens", 151).put("cache_provider", "gemini")
                .put("duration_ms", 2000).put("ttft_ms", 1000)))
        assertEquals("入力 900 · 出力 80 · 推論 151 · 80.0 tok/s",
            replySpeed(Line.decode(wire, "s1"), null))
    }
}
