package com.aoitalk.mobile.work

import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test

class MemberDetailsTest {
    @Test fun memberDetailsKeepWorkReferencesSeparateFromTurnUsage() {
        val page = DidList(JSONObject("""{
            "skills":[{"id":"s","name":"調査"}],"learned":[{"id":"l","name":"比較"}],
            "memories":[{"id":"m","kind":"メモ","date":"2026-12-20","title":"好み","text":"短く"}],
            "related_tasks":[{"id":"t","title":"再確認"}],"lent_tools":["検索","ファイル"],
            "turns":[{"run_id":"a","state":"done","started_at":"2026-12-30T09:00:00+09:00",
                "ended_at":"2026-12-30T00:01:02Z","usage":["入力 10","出力 5"]},
                {"run_id":"b","state":"running","started_at":"2026-12-30T00:01:10Z"}]
        }"""))
        assertEquals(listOf("調査"), page.skills)
        assertEquals(listOf("比較"), page.learned)
        assertEquals("好み　メモ　2026-12-20", page.memories.single().label)
        assertEquals("短く", page.memories.single().text)
        assertEquals("t" to "再確認", page.relatedTasks.single())
        assertEquals(listOf("検索", "ファイル"), page.lentTools)
        assertEquals("1分2秒　入力 10　出力 5", page.turns.first().measurements())
        assertEquals("", page.turns.last().measurements())
        assertFalse(DidList(JSONObject("""{"turns":[]}""")).hasReferences)
    }

    @Test fun invalidIntervalsNeverShowInventedTimes() {
        fun measure(end: String) = DidTurn(JSONObject().put("state", "done").put("run_id", "r")
            .put("started_at", "2026-12-30T00:00:00Z").put("ended_at", end)).measurements()
        assertEquals("", measure("不明"))
        assertEquals("", measure("2026-12-29T23:59:59Z"))
        assertEquals("1秒未満", measure("2026-12-30T00:00:00.032Z"))
    }
}
