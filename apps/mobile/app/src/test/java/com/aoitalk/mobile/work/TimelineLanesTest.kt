package com.aoitalk.mobile.work

import java.time.Instant
import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class TimelineLanesTest {
    private val base = Instant.parse("2026-12-28T01:00:00Z")
    private fun at(minute: Int) = base.plusSeconds(minute * 60L).toString()
    private val now = base.plusSeconds(40 * 60L).toEpochMilli()

    private fun run(from: Int, to: Int? = null, state: String = if (to == null) "running" else "done",
                    reason: String? = null, model: String = "m") =
        JSONObject().put("run_id", "r$from").put("model", model).put("state", state).put("reason", reason)
            .put("started_at", at(from)).put("ended_at", to?.let(::at))

    private fun lane(vararg runs: JSONObject, lead: Boolean = false) =
        JSONObject().put("member_id", "a").put("label", "Codex").put("logo", "")
            .put("lead", lead).put("runs", JSONArray(runs.toList()))

    private fun row(id: String, vararg lanes: JSONObject, status: String = "done", asks: Int = 0,
                    waitsUntil: String? = null): TimelineChat {
        val chat = JSONObject().put("id", id).put("card_id", id).put("title", "仕事$id")
            .put("created_at", at(0)).put("updated_at", at(0)).put("status", status)
            .put("asks", asks).put("waits_until", waitsUntil)
        return TimelineChat(JSONObject().put("chat", chat).put("lanes", JSONArray(lanes.toList())))
    }

    @Test fun runsShowTheRecordedModelEndingAndDuration() {
        val lane = TimelineLane(lane(
            run(0, 5, "limited", "quota_exhausted", "one"),
            run(10, 12, "failed", "知らない理由"),
            run(20),
        ))
        val parts = partsOf(lane, now)
        assertEquals(listOf("off" to 300000L, "bad" to 120000L, "run" to 1200000L),
            parts.map { it.tone to it.end - it.start })
        assertTrue(parts.first().tip.startsWith("Codex：交代（利用上限）\n"))
        assertTrue(parts.first().tip.endsWith("（5分）"))
        assertEquals("失敗", ending("failed", "知らない理由"))
        assertEquals("20分", laneTime(lane, now))
    }

    @Test fun liveFirstWithLeadAboveOverlappingMembers() {
        val list = tracks(listOf(
            row("old", lane(run(30, 38), lead = true)),
            row("wait", status = "queued"),
            row("ask", status = "blocked", asks = 1),
            row("p", lane(run(0, 2), lead = true), lane(run(3, 10), run(12, 14)),
                lane(run(5, 8), run(20)), status = "running"),
        ), now)
        assertEquals(listOf(
            Triple("p", true, "20分"), Triple("ask", false, "返事待ち"),
            Triple("wait", false, "空き待ち"), Triple("old", false, "8分"),
        ), list.map { Triple(it.chat.id, it.running, it.time) })
        assertEquals(listOf(1, 3, 1), list.first().rows.map { it.size })
        assertEquals(Window(base.toEpochMilli(), now), windowOf(Instant.parse(at(-300)).toEpochMilli(), list, now))
        assertEquals(Instant.parse(at(20)).toEpochMilli(), windowOf(Instant.parse(at(20)).toEpochMilli(), list, now).from)
    }

    @Test fun pauseOverridesWaitingForCapacity() {
        val later = row("q", status = "queued", waitsUntil = at(50))
        val past = row("q", status = "queued", waitsUntil = at(0))
        assertTrue(tracks(listOf(later), now).single().time.endsWith("から"))
        assertEquals("空き待ち", tracks(listOf(past), now).single().time)
        assertEquals("一時停止中", tracks(listOf(later), now, true).single().time)
    }

    @Test fun overviewOrdersQueueByPriorityThenAgeAndResultsByLocalDay() {
        fun chat(id: String, status: String, minute: Int, priority: Int = 0) =
            ChatRow(row(id, status = status).chat.json.put("created_at", at(minute))
                .put("finished_at", at(minute)).put("priority", priority))
        val day = base.atZone(java.time.ZoneId.systemDefault()).toLocalDate()
        val groups = overviewGroups(listOf(
            chat("past", "failed", -1440), chat("later", "queued", 2), chat("first", "queued", 1),
            chat("urgent", "queued", 3, 1), chat("ask", "blocked", 0), chat("complete", "done", 0),
            chat("active", "running", 0), chat("failed", "failed", 1),
        ), day)
        assertEquals(listOf("実行中", "返事待ち", "空き待ち", "今日の結果"), groups.map { it.first })
        assertEquals(listOf(listOf("active"), listOf("ask"), listOf("urgent", "first", "later"),
            listOf("failed", "complete")), groups.map { group -> group.second.map { it.id } })
    }

    @Test fun finishedTracksCountOverlapsOnceAndOmitGaps() {
        val newer = row("new", lane(run(0, 7), run(20, 25)), lane(run(2, 5), run(4, 10)))
        val older = row("old", lane(run(0, 12)))
        val list = tracks(listOf(older, newer), now)
        assertEquals(listOf("new" to "15分", "old" to "12分"), list.map { it.chat.id to it.time })
        assertEquals(Window(now - 60_000, now), windowOf(base.toEpochMilli(), emptyList(), now))
    }

    @Test fun runsBeforeThePeriodAreLeftOutButLiveChatsStay() {
        val rows = listOf(row("old", lane(run(0, 5))), row("part", lane(run(0, 5), run(32, 34)), lane(run(1, 2))),
            row("live", lane(run(3)), status = "running"), row("wait", status = "queued"))
        val kept = within(rows, now - 600_000)
        assertEquals(listOf("part" to listOf(1), "live" to listOf(1), "wait" to emptyList()),
            kept.map { it.chat.id to it.lanes.map { lane -> lane.runs.size } })
    }

    @Test fun waitingIsNotShownAsFailed() {
        assertEquals("waiting", memberMark("waiting", "利用枠が戻るのを待っています"))
        assertEquals("failed", memberMark("resting", "失敗しました"))
        assertEquals(listOf("asking", "halted", "halted", "waiting"), listOf(chatMark("blocked", 1, false),
            chatMark("blocked", 0, false), chatMark("queued", 0, true), chatMark("queued", 0, false)))
    }
}
