package com.aoitalk.mobile.docs

import android.net.Uri
import com.aoitalk.mobile.JsonReply
import com.aoitalk.mobile.MobileClient
import com.aoitalk.mobile.ProtocolError
import com.aoitalk.mobile.RequestError
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.emptyFlow
import kotlinx.coroutines.runBlocking
import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test
import java.io.IOException
import java.io.InputStream

class RecordBenchmarkTest {

    private fun nodeJson(id: String, title: String, parentId: String? = "bench-root"): JSONObject =
        JSONObject()
            .put("id", id)
            .put("title", title)
            .put("updated_at", "2026-12-26T00:00:00Z")
            .put("permission", "write")
            .put("node_type", "node")
            .put("docs_library_id", "lib-1")
            .apply { if (parentId != null) put("parent_id", parentId) }

    private fun fakeClient(role: String = "admin", handle: (String, Array<out Any?>) -> Any?): MobileClient =
        object : MobileClient {
            override val scope: String = "test-scope"
            override val userId: String = "u-1"
            override val username: String = "tester"
            override val role: String = role
            override val server: String = "https://localhost"
            override val online: StateFlow<Boolean> = MutableStateFlow(true)
            override val permissionRevision: StateFlow<Long> = MutableStateFlow(0L)
            override val events: Flow<JSONObject> = emptyFlow()
            override val projectId: StateFlow<String?> = MutableStateFlow(null)
            override val spaceId: StateFlow<String?> = MutableStateFlow(null)
            override val dotsPending: StateFlow<Boolean> = MutableStateFlow(false)
            override fun setDotsPending(pending: Boolean) = error("unexpected: setDotsPending")
            override fun sessionEvents(sessionId: String): Flow<JSONObject> = error("unexpected: sessionEvents")
            override fun sendEvent(sessionId: String, payload: JSONObject): Boolean = error("unexpected: sendEvent")
            override suspend fun selectProject(id: String?, spaceId: String?) = error("unexpected: selectProject")
            override suspend fun localTasks(): List<JSONObject> = error("unexpected: localTasks")
            @Suppress("UNCHECKED_CAST")
            override suspend fun localRows(table: String, limit: Int): List<JSONObject> =
                handle("localRows", arrayOf<Any?>(table, limit)) as List<JSONObject>
            override suspend fun queueEdit(
                table: String,
                action: String,
                entityId: String,
                patch: JSONObject,
                baseUpdatedAt: String?,
            ): String = error("unexpected: queueEdit")
            override suspend fun flushEdits() = error("unexpected: flushEdits")
            override suspend fun readSecret(name: String): String? = error("unexpected: readSecret")
            override suspend fun writeSecret(name: String, value: String?) = error("unexpected: writeSecret")
            override suspend fun readLocal(key: String): JSONObject? = error("unexpected: readLocal")
            override suspend fun writeLocal(key: String, value: JSONObject?) = error("unexpected: writeLocal")
            override suspend fun cachedGet(path: String, query: Map<String, String>): JsonReply? =
                handle("cachedGet", arrayOf<Any?>(path, query)) as JsonReply?
            override suspend fun get(path: String, query: Map<String, String>, cache: Boolean): JsonReply =
                handle("get", arrayOf<Any?>(path, query, cache)) as JsonReply
            override suspend fun send(
                method: String,
                path: String,
                body: JSONObject?,
                query: Map<String, String>,
                expectedUpdatedAt: String?,
                idempotencyKey: String?,
            ): JsonReply = handle("send", arrayOf<Any?>(method, path, body, query, expectedUpdatedAt, idempotencyKey)) as JsonReply
            override suspend fun upload(
                path: String,
                uri: Uri,
                field: String,
                fields: Map<String, String>,
                query: Map<String, String>,
            ): JsonReply = error("unexpected: upload")
            override fun mediaGeneration(): String = error("unexpected: mediaGeneration")
            override fun sealMedia(slot: String, bytes: ByteArray): ByteArray = error("unexpected: sealMedia")
            override fun openMedia(slot: String, bytes: ByteArray): ByteArray = error("unexpected: openMedia")
            override suspend fun clearHttpCache() = error("unexpected: clearHttpCache")
            override suspend fun postMediaBytes(path: String, body: JSONObject, maxBytes: Int): ByteArray =
                error("unexpected: postMediaBytes")
            override suspend fun streamMedia(path: String, query: Map<String, String>, consume: (InputStream) -> Unit) =
                error("unexpected: streamMedia")
            override suspend fun mediaBytes(path: String, maxBytes: Int, query: Map<String, String>): ByteArray =
                error("unexpected: mediaBytes")
            override suspend fun download(path: String, uri: Uri, query: Map<String, String>) =
                error("unexpected: download")
        }

    private fun benchmarkColumns(): List<RecordColumn> = listOf(
        RecordColumn("c-model", "モデル名", "text", BENCHMARK_MODEL_KEY),
        RecordColumn("c-char", "キャラクター", "text", BENCHMARK_CHARACTER_KEY),
        RecordColumn("c-suite", "試験種別", "text", BENCHMARK_SUITE_KEY),
        RecordColumn("c-date", "計測日", "date", BENCHMARK_MEASURED_AT_KEY),
        RecordColumn("c-tps", "生成速度", "number", "model_benchmark_tokens_per_second"),
        RecordColumn("c-ttft", "TTFT", "number", "model_benchmark_ttft_seconds"),
        RecordColumn("c-vram", "VRAM", "number", "model_benchmark_vram_gb"),
        RecordColumn("c-comp", "完了時間", "number", "model_benchmark_completion_seconds"),
        RecordColumn("c-cont", "継続率", "number", "model_benchmark_continue_rate"),
        RecordColumn("c-ref", "拒否率", "number", "model_benchmark_refusal_rate"),
    )

    private fun benchmarkRow(
        id: String,
        model: String,
        character: String = "",
        suite: String = "会話試験",
        measuredAt: String = "2026-12-25",
        tps: Double? = null,
        ttft: Double? = null,
        vram: Double? = null,
        completion: Double? = null,
        continueRate: Double? = null,
        refusalRate: Double? = null,
    ): RecordRow {
        val cells = mutableMapOf(
            "c-model" to model,
            "c-char" to character,
            "c-suite" to suite,
            "c-date" to measuredAt,
        )
        val numbers = mutableMapOf<String, Double>()
        tps?.let { cells["c-tps"] = formatPlainNumber(it); numbers["c-tps"] = it }
        ttft?.let { cells["c-ttft"] = formatPlainNumber(it); numbers["c-ttft"] = it }
        vram?.let { cells["c-vram"] = formatPlainNumber(it); numbers["c-vram"] = it }
        completion?.let { cells["c-comp"] = formatPlainNumber(it); numbers["c-comp"] = it }
        continueRate?.let { cells["c-cont"] = formatPlainNumber(it); numbers["c-cont"] = it }
        refusalRate?.let { cells["c-ref"] = formatPlainNumber(it); numbers["c-ref"] = it }
        return RecordRow(Node(nodeJson(id, "$model $suite")), cells, numbers)
    }

    @Test
    fun benchmarkMetricSpecsCoverAll14MetricsWith5Primary() {
        assertEquals(14, BENCHMARK_METRICS.size)
        assertEquals(5, BENCHMARK_METRICS.count { it.primary })
        assertEquals(
            listOf(
                "model_benchmark_tokens_per_second",
                "model_benchmark_ttft_seconds",
                "model_benchmark_vram_gb",
                "model_benchmark_completion_seconds",
                "model_benchmark_continue_rate",
            ),
            BENCHMARK_METRICS.filter { it.primary }.map { it.systemKey },
        )
        assertEquals(14, BENCHMARK_METRICS.map { it.systemKey }.toSet().size)
    }

    @Test
    fun cleanCharacterLabelStripsTrailingSlugAndDefaultsBlankToUnrecorded() {
        assertEquals("未記録", cleanCharacterLabel(null))
        assertEquals("未記録", cleanCharacterLabel(""))
        assertEquals("未記録", cleanCharacterLabel("   "))
        assertEquals("未記録", cleanCharacterLabel("（kotonoha_aoi）"))
        assertEquals("琴葉葵（通常版・共有版）", cleanCharacterLabel("琴葉葵（通常版・共有版・kotonoha_aoi_general）"))
        assertEquals("琴葉葵", cleanCharacterLabel("琴葉葵（kotonoha_aoi_01）"))
        assertEquals("ずんだもん（標準）", cleanCharacterLabel("ずんだもん（標準）"))
    }

    @Test
    fun matchesRecordQueryMatchesCleanedCharacterLabelAndRawFields() {
        val cols = benchmarkColumns()
        val row = benchmarkRow(
            id = "r1",
            model = "edama-petit-0.1-31b-a3b-roleplay-ja MXFP4_MOE",
            character = "鳴花ヒメ（通常版・meika_hime_general）",
            suite = "会話試験",
            tps = 136.8,
        )
        assertTrue(matchesRecordQuery(row, cols, ""))
        assertTrue(matchesRecordQuery(row, cols, "鳴花ヒメ（通常版）"))
        assertTrue(matchesRecordQuery(row, cols, "meika_hime_general"))
        assertTrue(matchesRecordQuery(row, cols, "MXFP4_MOE"))
        assertFalse(matchesRecordQuery(row, cols, "ずんだもん"))
        assertEquals(listOf("r1"), filterRecordRows(listOf(row), cols, "鳴花ヒメ（通常版）").map { it.node.id })
    }

    @Test
    fun shortenModelNamesPreservesQuantizationAndAvoidsCollisions() {
        val m1 = "Qwen3.5-35B-A3B-Uncensored-HauhauCS-Aggressive-Q4_K_M"
        val m2 = "Qwen3.5-35B-A3B-Uncensored-HauhauCS-Aggressive-NVFP4"
        val shortMap = shortenModelNames(listOf(m1, m2), maxLen = 34)
        assertEquals(2, shortMap.size)
        assertTrue(shortMap[m1]!!.endsWith("Q4_K_M"))
        assertTrue(shortMap[m2]!!.endsWith("NVFP4"))
        assertTrue(shortMap[m1]!!.length <= 34)
        assertTrue(shortMap[m2]!!.length <= 34)
        assertNotEquals(shortMap[m1], shortMap[m2])

        // Names differing only in the middle must still map to distinct display names
        val c1 = "VeryLongModelFamilyName-VariantAlpha-SharedMiddlePart-Q4_K_M"
        val c2 = "VeryLongModelFamilyName-VariantBeta-SharedMiddlePart-Q4_K_M"
        val c3 = "VeryLongModelFamilyName-VariantGamma-SharedMiddlePart-Q4_K_M"
        val collided = shortenModelNames(listOf(c1, c2, c3), maxLen = 34)
        assertEquals(3, collided.values.toSet().size)
        assertTrue(collided.values.all { it.endsWith("Q4_K_M") })

        // Extreme collision where middle tokens also match at boundary still guarantees uniqueness
        val e1 = "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA-1-BBBBBBBBBBBBBBBBBBBB-Q4_K_M"
        val e2 = "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA-2-BBBBBBBBBBBBBBBBBBBB-Q4_K_M"
        val extreme = shortenModelNames(listOf(e1, e2), maxLen = 24)
        assertEquals(2, extreme.values.toSet().size)

        // Regression: no delimiters near the end (tokenEnd reaches full.length) must not throw StringIndexOutOfBoundsException
        val nd1 = "SuperLongModelWithoutDelimitersAtAllAlphaSuffix"
        val nd2 = "SuperLongModelWithoutDelimitersAtAllBetaSuffix"
        val noDelim = shortenModelNames(listOf(nd1, nd2), maxLen = 24)
        assertEquals(2, noDelim.values.toSet().size)
    }

    @Test
    fun formattingHandlesNullNonFiniteAndJapaneseLocale() {
        assertEquals("—", formatMetricValue(null, " tok/s"))
        assertEquals("—", formatMetricValue(Double.NaN, " tok/s"))
        assertEquals("—", formatMetricValue(Double.POSITIVE_INFINITY, " 秒"))
        assertEquals("1,234.57 tok/s", formatMetricValue(1234.567, " tok/s"))
        assertEquals("100%", formatMetricValue(100.0, "%"))
        assertEquals("0 秒", formatMetricValue(-0.0, " 秒"))
        assertEquals("12,345.679", formatGroupedNumber(12345.6789))
        assertEquals("—", formatGroupedNumber(Double.NaN))
    }

    @Test
    fun aggregateBenchmarkMetricRespectsHigherIsBetterMissingValuesAndFullNameKeys() {
        val cols = benchmarkColumns()
        val longA = "VeryLongModelFamilyName-VariantAlpha-SharedMiddlePart-Q4_K_M"
        val longB = "VeryLongModelFamilyName-VariantBeta-SharedMiddlePart-Q4_K_M"
        val rows = listOf(
            benchmarkRow("r1", longA, character = "琴葉葵（kotonoha_aoi）", tps = 40.0, ttft = 0.8, continueRate = 80.0),
            benchmarkRow("r2", longA, character = "琴葉葵", tps = 60.0, ttft = 0.4, continueRate = null),
            benchmarkRow("r3", longB, character = "", tps = 80.0, ttft = 1.2, continueRate = 100.0),
            benchmarkRow("r4", "NoSpeedModel", character = "ずんだもん（zunda）", tps = null, ttft = null, continueRate = null),
        )

        // Higher-is-better (生成速度): longB (80) > longA (50), NoSpeedModel (null) at end
        val speedSpec = BENCHMARK_METRICS.first { it.systemKey == "model_benchmark_tokens_per_second" }
        val speedSummary = aggregateBenchmarkMetric(rows, cols, speedSpec, BenchmarkAxis.MODEL)
        assertEquals(3, speedSummary.recordedRowCount)
        assertEquals(4, speedSummary.totalRowCount)
        assertEquals(80.0, speedSummary.maxValue, 0.0001)
        assertEquals(listOf(longB, longA, "NoSpeedModel"), speedSummary.groups.map { it.key })
        assertEquals(80.0, speedSummary.groups[0].value!!, 0.0001)
        assertEquals(50.0, speedSummary.groups[1].value!!, 0.0001)
        assertEquals(2, speedSummary.groups[1].sampleCount)
        assertNull("Missing metric must stay null, never 0.0", speedSummary.groups[2].value)
        assertEquals(0, speedSummary.groups[2].sampleCount)
        assertEquals(1, speedSummary.groups[2].rowCount)
        // Colliding shortened names must remain unique
        assertEquals(3, speedSummary.groups.map { it.displayLabel }.toSet().size)

        // Lower-is-better (TTFT): longA (0.6) < longB (1.2), NoSpeedModel (null) at end
        val ttftSpec = BENCHMARK_METRICS.first { it.systemKey == "model_benchmark_ttft_seconds" }
        val ttftSummary = aggregateBenchmarkMetric(rows, cols, ttftSpec, BenchmarkAxis.MODEL)
        assertEquals(listOf(longA, longB, "NoSpeedModel"), ttftSummary.groups.map { it.key })
        assertEquals(0.6, ttftSummary.groups[0].value!!, 0.0001)
        assertEquals(1.2, ttftSummary.groups[1].value!!, 0.0001)
        assertNull(ttftSummary.groups[2].value)

        // Percentage metric maxValue is always 100.0; Character axis merges cleaned labels
        val contSpec = BENCHMARK_METRICS.first { it.systemKey == "model_benchmark_continue_rate" }
        val charSummary = aggregateBenchmarkMetric(rows, cols, contSpec, BenchmarkAxis.CHARACTER)
        assertEquals(100.0, charSummary.maxValue, 0.0001)
        assertEquals(2, charSummary.recordedRowCount)
        assertEquals(listOf("未記録", "琴葉葵", "ずんだもん"), charSummary.groups.map { it.key })
        assertEquals(100.0, charSummary.groups[0].value!!, 0.0001)
        // r2 has null continueRate so average for 琴葉葵 is 80/1 = 80 (not 80/2 = 40!)
        assertEquals(80.0, charSummary.groups[1].value!!, 0.0001)
        assertEquals(1, charSummary.groups[1].sampleCount)
        assertEquals(2, charSummary.groups[1].rowCount)
        assertNull(charSummary.groups[2].value)

        // Suite axis groups by suite_type with "不明" fallback
        val suiteRows = listOf(
            benchmarkRow("s1", "M1", suite = "会話試験", tps = 40.0),
            benchmarkRow("s2", "M2", suite = "会話試験", tps = 60.0),
            benchmarkRow("s3", "M3", suite = "", tps = 90.0),
        )
        val suiteSummary = aggregateBenchmarkMetric(suiteRows, cols, speedSpec, BenchmarkAxis.SUITE)
        assertEquals(listOf("不明", "会話試験"), suiteSummary.groups.map { it.key })
        assertEquals(90.0, suiteSummary.groups[0].value!!, 0.0001)
        assertEquals(50.0, suiteSummary.groups[1].value!!, 0.0001)
    }

    @Test
    fun aggregateRecordChartSupportsSumAverageDescendingAndExcludesMissing() {
        val cols = listOf(
            RecordColumn("c-cat", "カテゴリ", "text", "expense_category"),
            RecordColumn("c-amt", "金額", "number", "expense_amount"),
        )
        val rows = listOf(
            RecordRow(Node(nodeJson("e1", "昼食")), mapOf("c-cat" to "食費", "c-amt" to "1000"), mapOf("c-amt" to 1000.0)),
            RecordRow(Node(nodeJson("e2", "夕食")), mapOf("c-cat" to "食費", "c-amt" to "2000"), mapOf("c-amt" to 2000.0)),
            RecordRow(Node(nodeJson("e3", "電車")), mapOf("c-cat" to "交通費", "c-amt" to "2500"), mapOf("c-amt" to 2500.0)),
            RecordRow(Node(nodeJson("e4", "欠損")), mapOf("c-cat" to "食費", "c-amt" to ""), emptyMap()),
            RecordRow(Node(nodeJson("e5", "タイトルフォールバック")), mapOf("c-cat" to "", "c-amt" to "500"), mapOf("c-amt" to 500.0)),
        )

        val sums = aggregateRecordChart(rows, cols, "expense_category", "expense_amount", "sum")
        assertEquals(listOf("食費", "交通費", "タイトルフォールバック"), sums.map { it.label })
        assertEquals(3000.0, sums[0].value, 0.0001)
        assertEquals(2, sums[0].count)
        assertEquals(2500.0, sums[1].value, 0.0001)
        assertEquals(500.0, sums[2].value, 0.0001)

        val avgs = aggregateRecordChart(rows, cols, "expense_category", "expense_amount", "average")
        assertEquals(listOf("交通費", "食費", "タイトルフォールバック"), avgs.map { it.label })
        assertEquals(2500.0, avgs[0].value, 0.0001)
        assertEquals(1500.0, avgs[1].value, 0.0001)
        assertEquals(2, avgs[1].count)

        assertTrue(aggregateRecordChart(rows, cols, null, "expense_amount", "sum").isEmpty())
    }

    @Test
    fun computeRowRanksAndScatterAndSortReflectHigherIsBetterAndMissingLast() {
        val cols = benchmarkColumns()
        val r1 = benchmarkRow("r1", "ModelA", measuredAt = "2026-12-20", tps = 50.0, ttft = 0.3, continueRate = 90.0)
        val r2 = benchmarkRow("r2", "ModelB", measuredAt = "2026-12-25", tps = 100.0, ttft = 0.9, continueRate = 70.0)
        val r3 = benchmarkRow("r3", "ModelC", measuredAt = "2026-12-22", tps = 100.0, ttft = 0.5, continueRate = null)
        val r4 = benchmarkRow("r4", "ModelD", measuredAt = "", tps = null, ttft = null, continueRate = 100.0)
        val all = listOf(r1, r2, r3, r4)

        val ranksR1 = computeRowRanks(r1, all, cols).associateBy { it.metric.systemKey }
        // tps: r2=100, r3=100, r1=50 -> rank 3 / 3
        assertEquals(3, ranksR1["model_benchmark_tokens_per_second"]!!.rank)
        assertEquals(3, ranksR1["model_benchmark_tokens_per_second"]!!.total)
        assertEquals(100.0, ranksR1["model_benchmark_tokens_per_second"]!!.maxValue, 0.0001)
        // ttft (lower is better): r1=0.3 is best -> rank 1 / 3
        assertEquals(1, ranksR1["model_benchmark_ttft_seconds"]!!.rank)
        assertEquals(3, ranksR1["model_benchmark_ttft_seconds"]!!.total)
        // continue_rate: r4=100, r1=90, r2=70 -> rank 2 / 3
        assertEquals(2, ranksR1["model_benchmark_continue_rate"]!!.rank)
        assertEquals(3, ranksR1["model_benchmark_continue_rate"]!!.total)
        assertFalse(ranksR1.containsKey("model_benchmark_vram_gb"))

        // Scatter includes only rows with BOTH tps and continue_rate finite
        val scatter = buildSpeedContinueScatter(all, cols)
        assertEquals(listOf("r1", "r2"), scatter.map { it.row.node.id })

        // Sort by measured_at desc (default), missing always last
        assertEquals(listOf("r2", "r3", "r1", "r4"), sortBenchmarkRows(all, cols, null, descending = true).map { it.node.id })
        assertEquals(listOf("r1", "r3", "r2", "r4"), sortBenchmarkRows(all, cols, BENCHMARK_MEASURED_AT_KEY, descending = false).map { it.node.id })

        // Sort by TTFT (lower is better): descending=true puts best (lowest) first, missing last
        assertEquals(listOf("r1", "r3", "r2", "r4"), sortBenchmarkRows(all, cols, "model_benchmark_ttft_seconds", descending = true).map { it.node.id })
        // descending=false flips order, missing STILL last
        assertEquals(listOf("r2", "r3", "r1", "r4"), sortBenchmarkRows(all, cols, "model_benchmark_ttft_seconds", descending = false).map { it.node.id })

        // Sort by tokens_per_second (higher is better): missing always last
        assertEquals(listOf("r2", "r3", "r1", "r4"), sortBenchmarkRows(all, cols, "model_benchmark_tokens_per_second", descending = true).map { it.node.id })
        assertEquals(listOf("r1", "r2", "r3", "r4"), sortBenchmarkRows(all, cols, "model_benchmark_tokens_per_second", descending = false).map { it.node.id })
    }

    @Test
    fun resolveEagerRecordTableMatchesAppOrRegistryRootOnly() {
        val appNode = Node(nodeJson("p1", "ローカルLLMベンチマーク", null)
            .put("display_props", JSONObject().put("supertag_app", "model_benchmark")))
        assertTrue(resolveEagerRecordTable(appNode, emptyList()))

        val ledgerNode = Node(nodeJson("ledger-1", "アプリケーション台帳", null))
        val ledgerTag = JSONObject()
            .put("id", "t-ledger").put("name", "アプリケーション台帳")
            .put("config_json", JSONObject().put("default_layout", "table").put("registry_root_id", "ledger-1"))
        assertTrue(resolveEagerRecordTable(ledgerNode, listOf(ledgerTag)))

        val sameNameOnly = Node(nodeJson("other-1", "アプリケーション台帳", null))
        assertFalse(resolveEagerRecordTable(sameNameOnly, listOf(ledgerTag)))
    }

    @Test
    fun localAndRemoteRecordTablesPopulateIdenticalNumbersWithoutZeroFillingMissing() = runBlocking {
        val parentRaw = nodeJson("bench-root", "ローカルLLMベンチマーク", null)
            .put("display_props", JSONObject().put("supertag_app", "model_benchmark"))
        val r1Raw = nodeJson("rec-1", "ModelA")
        val r2Raw = nodeJson("rec-2", "ModelB")
        val tag = JSONObject()
            .put("id", "tag-bench").put("name", "モデルベンチマーク").put("system_key", "model_benchmark")
        val fModel = JSONObject().put("id", "f-model").put("supertag_id", "tag-bench")
            .put("name", "モデル名").put("field_type", "text").put("system_key", BENCHMARK_MODEL_KEY).put("sort_order", 1.0)
        val fTps = JSONObject().put("id", "f-tps").put("supertag_id", "tag-bench")
            .put("name", "生成速度").put("field_type", "number").put("system_key", "model_benchmark_tokens_per_second").put("sort_order", 2.0)
        val fVram = JSONObject().put("id", "f-vram").put("supertag_id", "tag-bench")
            .put("name", "VRAM").put("field_type", "number").put("system_key", "model_benchmark_vram_gb").put("sort_order", 3.0)
        val fields = listOf(fModel, fTps, fVram)
        val stFields = listOf(
            JSONObject().put("supertag_id", "tag-bench").put("field_id", "f-model").put("sort_order", 1.0),
            JSONObject().put("supertag_id", "tag-bench").put("field_id", "f-tps").put("sort_order", 2.0),
            JSONObject().put("supertag_id", "tag-bench").put("field_id", "f-vram").put("sort_order", 3.0),
        )
        val links = listOf(
            JSONObject().put("node_id", "rec-1").put("supertag_id", "tag-bench"),
            JSONObject().put("node_id", "rec-2").put("supertag_id", "tag-bench"),
        )
        val values = listOf(
            JSONObject().put("node_id", "rec-1").put("field_id", "f-model").put("value_text", "ModelA"),
            JSONObject().put("node_id", "rec-1").put("field_id", "f-tps").put("value_number", 42.125),
            JSONObject().put("node_id", "rec-1").put("field_id", "f-vram").put("value_number", 12.5),
            JSONObject().put("node_id", "rec-2").put("field_id", "f-model").put("value_text", "ModelB"),
            JSONObject().put("node_id", "rec-2").put("field_id", "f-tps").put("value_number", 0.0),
            JSONObject().put("node_id", "rec-2").put("field_id", "f-vram").put("value_number", JSONObject.NULL),
        )

        val target = resolveRecordTableTarget(Node(parentRaw), listOf(tag))!!
        val localTable = buildLocalRecordTable(target, listOf(Node(r1Raw), Node(r2Raw)), emptyMap(), links, stFields, fields, values)!!

        val branch = parsePage(
            JSONObject().put("parent", parentRaw).put("nodes", JSONArray(listOf(r1Raw, r2Raw))).put("has_children_ids", JSONArray()),
            "bench-root", null, offline = false,
        )
        val client = fakeClient { method, args ->
            when (method) {
                "localRows" -> emptyList<JSONObject>()
                "get" -> {
                    val path = args[0] as String
                    val id = if (path.endsWith("/rec-1")) "rec-1" else "rec-2"
                    val raw = if (id == "rec-1") r1Raw else r2Raw
                    JsonReply(JSONObject()
                        .put("node", raw)
                        .put("supertags", JSONArray(listOf(tag)))
                        .put("fields", JSONArray(fields))
                        .put("supertag_fields", JSONArray(stFields))
                        .put("field_values", JSONArray(values.filter { it.str("node_id") == id })))
                }
                else -> error("unexpected: $method")
            }
        }
        val emissions = mutableListOf<RecordTableData?>()
        loadRecordTable(client, branch, null, listOf(tag)) { emissions.add(it) }
        val remoteTable = emissions.last()!!

        assertEquals(localTable.rows.map { it.numbers }, remoteTable.rows.map { it.numbers })
        assertEquals(42.125, remoteTable.rows[0].numbers["f-tps"]!!, 0.0001)
        assertEquals(12.5, remoteTable.rows[0].numbers["f-vram"]!!, 0.0001)
        assertEquals(0.0, remoteTable.rows[1].numbers["f-tps"]!!, 0.0001)
        assertFalse("Missing/null VRAM must not be filled with 0.0", remoteTable.rows[1].numbers.containsKey("f-vram"))
    }

    @Test
    fun offlineLoadRecordTablePrefersCachedGetAndMergesLocalFallbackWithoutZeroFilling() = runBlocking {
        val parentRaw = nodeJson("bench-root", "ローカルLLMベンチマーク", null)
            .put("display_props", JSONObject().put("supertag_app", "model_benchmark"))
        val r1Raw = nodeJson("rec-1", "CachedModel")
        val r2Raw = nodeJson("rec-2", "LocalOnlyModel")
        val r3Raw = nodeJson("rec-3", "NonRecordNote")
        val tag = JSONObject()
            .put("id", "tag-bench").put("name", "モデルベンチマーク").put("system_key", "model_benchmark")
        val fModel = JSONObject().put("id", "f-model").put("supertag_id", "tag-bench")
            .put("name", "モデル名").put("field_type", "text").put("system_key", BENCHMARK_MODEL_KEY).put("sort_order", 1.0)
        val fTps = JSONObject().put("id", "f-tps").put("supertag_id", "tag-bench")
            .put("name", "生成速度").put("field_type", "number").put("system_key", "model_benchmark_tokens_per_second").put("sort_order", 2.0)
        val fVram = JSONObject().put("id", "f-vram").put("supertag_id", "tag-bench")
            .put("name", "VRAM").put("field_type", "number").put("system_key", "model_benchmark_vram_gb").put("sort_order", 3.0)

        val branch = parsePage(
            JSONObject().put("parent", parentRaw).put("nodes", JSONArray(listOf(r1Raw, r2Raw, r3Raw))).put("has_children_ids", JSONArray()),
            "bench-root", null, offline = true,
        )

        val cachedPaths = java.util.Collections.synchronizedList(mutableListOf<String>())
        val client = fakeClient { method, args ->
            when (method) {
                "cachedGet" -> {
                    val path = args[0] as String
                    cachedPaths.add(path)
                    when {
                        // rec-1 hits HTTP cache with newer values (99.5) than localRows (10.0)
                        path.endsWith("/rec-1") -> JsonReply(JSONObject()
                            .put("node", r1Raw)
                            .put("supertags", JSONArray(listOf(tag)))
                            .put("fields", JSONArray(listOf(fModel, fTps, fVram)))
                            .put("supertag_fields", JSONArray())
                            .put("field_values", JSONArray(listOf(
                                JSONObject().put("node_id", "rec-1").put("field_id", "f-model").put("value_text", "CachedModel"),
                                JSONObject().put("node_id", "rec-1").put("field_id", "f-tps").put("value_number", 99.5),
                                JSONObject().put("node_id", "rec-1").put("field_id", "f-vram").put("value_number", 16.0),
                            ))), offline = true)
                        // rec-3 hits HTTP cache and has no benchmark tag
                        path.endsWith("/rec-3") -> JsonReply(JSONObject()
                            .put("node", r3Raw)
                            .put("supertags", JSONArray())
                            .put("fields", JSONArray())
                            .put("supertag_fields", JSONArray())
                            .put("field_values", JSONArray()), offline = true)
                        // rec-2 misses HTTP cache
                        else -> null
                    }
                }
                "localRows" -> {
                    when (args[0] as String) {
                        "knowledge_node_supertags" -> listOf(
                            JSONObject().put("node_id", "rec-1").put("supertag_id", "tag-bench"),
                            JSONObject().put("node_id", "rec-2").put("supertag_id", "tag-bench"),
                        )
                        "knowledge_supertag_fields" -> listOf(
                            JSONObject().put("supertag_id", "tag-bench").put("field_id", "f-model").put("sort_order", 1.0),
                            JSONObject().put("supertag_id", "tag-bench").put("field_id", "f-tps").put("sort_order", 2.0),
                            JSONObject().put("supertag_id", "tag-bench").put("field_id", "f-vram").put("sort_order", 3.0),
                        )
                        "knowledge_fields" -> listOf(fModel, fTps, fVram)
                        // Simulate 1000-row truncation: rec-2 is missing f-vram
                        "knowledge_field_values" -> listOf(
                            JSONObject().put("node_id", "rec-1").put("field_id", "f-tps").put("value_number", 10.0),
                            JSONObject().put("node_id", "rec-2").put("field_id", "f-model").put("value_text", "LocalOnlyModel"),
                            JSONObject().put("node_id", "rec-2").put("field_id", "f-tps").put("value_number", 55.0),
                        )
                        else -> emptyList()
                    }
                }
                else -> error("unexpected offline call: $method")
            }
        }

        val emissions = mutableListOf<RecordTableData?>()
        loadRecordTable(client, branch, null, listOf(tag)) { emissions.add(it) }

        assertEquals(3, cachedPaths.size)
        assertEquals(setOf("/api/docs/nodes/rec-1", "/api/docs/nodes/rec-2", "/api/docs/nodes/rec-3"), cachedPaths.toSet())
        val table = emissions.single()!!
        assertFalse(table.loadingMore)
        assertEquals(listOf("rec-1", "rec-2"), table.rows.map { it.node.id })
        // rec-1 uses cachedGet value (99.5), not stale localRows value (10.0)
        assertEquals(99.5, table.rows[0].numbers["f-tps"]!!, 0.0001)
        assertEquals(16.0, table.rows[0].numbers["f-vram"]!!, 0.0001)
        // rec-2 uses localRows fallback; missing f-vram remains absent (not 0.0)
        assertEquals(55.0, table.rows[1].numbers["f-tps"]!!, 0.0001)
        assertFalse(table.rows[1].numbers.containsKey("f-vram"))
        assertEquals("", table.rows[1].cells["f-vram"])
        assertFalse("rec-3" in table.hiddenIds)
    }

    @Test
    fun offlineLoadRecordTableSkipsLocalRowsWhenAllCandidatesHitCache() = runBlocking {
        val parentRaw = nodeJson("bench-root", "ローカルLLMベンチマーク", null)
            .put("display_props", JSONObject().put("supertag_app", "model_benchmark"))
        val r1Raw = nodeJson("rec-1", "CachedModel")
        val tag = JSONObject()
            .put("id", "tag-bench").put("name", "モデルベンチマーク").put("system_key", "model_benchmark")
        val fTps = JSONObject().put("id", "f-tps").put("supertag_id", "tag-bench")
            .put("name", "生成速度").put("field_type", "number").put("system_key", "model_benchmark_tokens_per_second").put("sort_order", 1.0)
        val branch = parsePage(
            JSONObject().put("parent", parentRaw).put("nodes", JSONArray(listOf(r1Raw))).put("has_children_ids", JSONArray()),
            "bench-root", null, offline = true,
        )
        val client = fakeClient { method, _ ->
            when (method) {
                "cachedGet" -> JsonReply(JSONObject()
                    .put("node", r1Raw)
                    .put("supertags", JSONArray(listOf(tag)))
                    .put("fields", JSONArray(listOf(fTps)))
                    .put("supertag_fields", JSONArray())
                    .put("field_values", JSONArray(listOf(
                        JSONObject().put("node_id", "rec-1").put("field_id", "f-tps").put("value_number", 77.7),
                    ))), offline = true)
                "localRows" -> error("localRows must not be called when every candidate hits cachedGet")
                else -> error("unexpected: $method")
            }
        }
        val emissions = mutableListOf<RecordTableData?>()
        loadRecordTable(client, branch, null, listOf(tag)) { emissions.add(it) }
        val table = emissions.single()!!
        assertEquals(77.7, table.rows.single().numbers["f-tps"]!!, 0.0001)
    }

    @Test
    fun offlineLoadRecordTablePropagatesCancellation() = runBlocking {
        val parentRaw = nodeJson("bench-root", "ローカルLLMベンチマーク", null)
            .put("display_props", JSONObject().put("supertag_app", "model_benchmark"))
        val r1Raw = nodeJson("rec-1", "ModelA")
        val tag = JSONObject().put("id", "tag-bench").put("name", "モデルベンチマーク").put("system_key", "model_benchmark")
        val branch = parsePage(
            JSONObject().put("parent", parentRaw).put("nodes", JSONArray(listOf(r1Raw))).put("has_children_ids", JSONArray()),
            "bench-root", null, offline = true,
        )
        val client = fakeClient { method, _ ->
            if (method == "cachedGet") throw CancellationException("cancelled offline")
            else error("unexpected: $method")
        }
        var cancelled = false
        try {
            loadRecordTable(client, branch, null, listOf(tag)) {}
        } catch (_: CancellationException) {
            cancelled = true
        }
        assertTrue(cancelled)
    }

    @Test
    fun benchmarkRunsSkipsOfflineAndNonAdminAndHandlesErrorsSilently() = runBlocking {
        var calls = 0
        val nonAdmin = fakeClient(role = "member") { method, _ ->
            calls++
            error("should not call $method")
        }
        assertTrue(loadBenchmarkRunsForDocs(nonAdmin, online = true, docNodeIds = setOf("doc-1")).isEmpty())
        assertEquals(0, calls)

        val adminOffline = fakeClient(role = "admin") { method, _ ->
            calls++
            error("should not call $method")
        }
        assertTrue(loadBenchmarkRunsForDocs(adminOffline, online = false, docNodeIds = setOf("doc-1")).isEmpty())
        assertEquals(0, calls)

        for (failure in listOf(RequestError(403), RequestError(404), IOException("net"), ProtocolError())) {
            val failing = fakeClient(role = "admin") { method, _ ->
                assertEquals("get", method)
                throw failure
            }
            assertTrue(loadBenchmarkRunsForDocs(failing, online = true, docNodeIds = setOf("doc-1")).isEmpty())
        }

        // Malformed payload without runs array
        val malformed = fakeClient(role = "admin") { _, _ -> JsonReply(JSONObject().put("unexpected", true)) }
        assertTrue(loadBenchmarkRunsForDocs(malformed, online = true, docNodeIds = setOf("doc-1")).isEmpty())

        // CancellationException must be rethrown
        val cancelling = fakeClient(role = "admin") { _, _ -> throw CancellationException("stop") }
        var cancelled = false
        try {
            loadBenchmarkRunsForDocs(cancelling, online = true, docNodeIds = setOf("doc-1"))
        } catch (_: CancellationException) {
            cancelled = true
        }
        assertTrue(cancelled)
    }

    @Test
    fun benchmarkRunsMatchesDocsNodeIdsExcludesCancelledAndSupportsTurnsAndCompare() = runBlocking {
        val runsJson = JSONObject().put(
            "runs",
            JSONArray(
                listOf(
                    JSONObject()
                        .put("run_id", "20261226000001-aaaaaaaa")
                        .put("docs_node_id", "doc-1")
                        .put("status", "completed")
                        .put("labels", JSONArray(listOf("継続", "継続", "拒否")))
                        .put("turn_count", 3)
                        .put("model_label", "Qwen3-32B-Q4_K_M")
                        .put("character_label", "琴葉葵（通常版・kotonoha_aoi）")
                        .put("suite_label", "会話試験"),
                    JSONObject()
                        .put("run_id", "20261226000002-bbbbbbbb")
                        .put("docs_node_id", "doc-2")
                        .put("status", "cancelled")
                        .put("labels", JSONArray(listOf("継続")))
                        .put("turn_count", 1)
                        .put("model_label", "CancelledModel"),
                    JSONObject()
                        .put("run_id", "20261226000003-cccccccc")
                        .put("docs_node_id", "unmatched-doc")
                        .put("status", "completed")
                        .put("labels", JSONArray(listOf("継続")))
                        .put("turn_count", 1)
                        .put("model_label", "OtherDocModel"),
                    JSONObject()
                        .put("run_id", "20261226000004-dddddddd")
                        .put("docs_node_id", JSONObject.NULL)
                        .put("status", "completed")
                        .put("labels", JSONArray())
                        .put("turn_count", 0)
                        .put("model_label", "UnlinkedModel"),
                ),
            ),
        )
        val detailJson = JSONObject().put(
            "turns",
            JSONArray(
                listOf(
                    JSONObject().put("index", 1).put("user", "こんにちは").put("response", "やあ！").put("label", "継続"),
                    JSONObject().put("index", 2).put("user", "続きは？").put("response", "むずかしい").put("label", "拒否"),
                ),
            ),
        )
        val compareJson = JSONArray(
            listOf(
                JSONObject().put("run_id", "20261226000001-aaaaaaaa").put("response", "やあ！"),
                JSONObject().put("run_id", "20261226000099-ffffffff").put("response", "別モデル応答"),
            ),
        )

        val client = fakeClient(role = "admin") { method, args ->
            when (method) {
                "get" -> {
                    val path = args[0] as String
                    val cache = args[2] as Boolean
                    assertFalse("model-lab endpoints must use cache=false", cache)
                    when (path) {
                        "/api/model-lab/runs" -> JsonReply(runsJson)
                        "/api/model-lab/runs/20261226000001-aaaaaaaa" -> JsonReply(detailJson)
                        else -> error("unexpected GET: $path")
                    }
                }
                "send" -> {
                    assertEquals("POST", args[0])
                    assertEquals("/api/model-lab/compare", args[1])
                    assertEquals("こんにちは", (args[2] as JSONObject).getString("user"))
                    JsonReply(compareJson)
                }
                else -> error("unexpected method: $method")
            }
        }

        val runsByDoc = loadBenchmarkRunsForDocs(client, online = true, docNodeIds = setOf("doc-1", "doc-2"))
        assertEquals(setOf("doc-1"), runsByDoc.keys)
        val meta = runsByDoc["doc-1"]!!
        assertEquals("20261226000001-aaaaaaaa", meta.runId)
        assertEquals("Qwen3-32B-Q4_K_M", meta.modelLabel)
        assertEquals("琴葉葵（通常版）", meta.characterLabel)
        assertEquals("会話試験", meta.suiteLabel)
        assertEquals(listOf("継続", "継続", "拒否"), meta.labels)
        assertEquals(3, meta.turnCount)
        assertEquals(2, firstBreakTurnIndex(meta.labels))
        assertEquals(-1, firstBreakTurnIndex(listOf("継続", "継続（反応薄い）")))
        assertEquals(-1, firstBreakTurnIndex(emptyList()))

        val turns = loadBenchmarkRunTurns(client, meta.runId)
        assertEquals(2, turns.size)
        assertEquals(1, turns[0].index)
        assertEquals("こんにちは", turns[0].user)
        assertEquals("やあ！", turns[0].response)
        assertEquals("継続", turns[0].label)

        val matches = compareBenchmarkPrompt(client, "こんにちは", mapOf(meta.runId to meta))
        assertEquals(2, matches.size)
        assertEquals("Qwen3-32B-Q4_K_M", matches[0].modelLabel)
        assertEquals("琴葉葵（通常版）", matches[0].characterLabel)
        assertEquals("会話試験", matches[0].suiteLabel)
        assertEquals("やあ！", matches[0].response)
        // Unmatched runId falls back to runId as modelLabel
        assertEquals("20261226000099-ffffffff", matches[1].modelLabel)
        assertEquals("別モデル応答", matches[1].response)
    }

    private fun benchmarkTarget(): RecordTableTarget = RecordTableTarget(
        tag = JSONObject()
            .put("id", "tag-bench")
            .put("name", "モデルベンチマーク")
            .put("system_key", BENCHMARK_APP_KEY),
        mode = "app",
        appKey = BENCHMARK_APP_KEY,
    )

    @Test
    fun docsPageCacheRetainsStateAppliesLruBoundAndIsolatesAccountAndProject() {
        val cache = DocsPageCache(maxEntries = 3)
        val keyA1 = DocsPageKey(scope = "acct-a", project = null, nodeId = "bench-root")
        val keyA2 = DocsPageKey(scope = "acct-a", project = "proj-1", nodeId = "bench-root")
        val keyB1 = DocsPageKey(scope = "acct-b", project = null, nodeId = "bench-root")
        val keyA3 = DocsPageKey(scope = "acct-a", project = null, nodeId = "other-page")

        val stateA1 = cache.getOrPut(keyA1)
        stateA1.panelState.query = "Qwen"
        stateA1.panelState.benchmarkTab = BenchmarkViewTab.RECORDS
        stateA1.panelState.benchmarkMetricKey = "model_benchmark_ttft_seconds"
        stateA1.panelState.benchmarkSortKey = "model_benchmark_vram_gb"
        stateA1.panelState.benchmarkSortDescending = false
        stateA1.panelState.toggleRowExpanded("rec-1")
        stateA1.scroll.save(listOf("acct-a", null, null, 0L, "bench-root"), 12, 44)
        val cols = benchmarkColumns()
        val row = benchmarkRow("rec-1", "Qwen3-32B", tps = 88.5, ttft = 0.42, vram = 18.2, completion = 5.1, continueRate = 95.0)
        stateA1.recordTable = RecordTableData(
            target = benchmarkTarget(),
            columns = cols,
            rows = listOf(row),
            hiddenIds = setOf("rec-1"),
            loadedCount = 1,
            totalCount = 1,
            loadingMore = false,
        )

        // Same key returns exact preserved state.
        val restored = cache.get(keyA1)!!
        assertEquals("Qwen", restored.panelState.query)
        assertEquals(BenchmarkViewTab.RECORDS, restored.panelState.benchmarkTab)
        assertEquals("model_benchmark_ttft_seconds", restored.panelState.benchmarkMetricKey)
        assertEquals("model_benchmark_vram_gb", restored.panelState.benchmarkSortKey)
        assertFalse(restored.panelState.benchmarkSortDescending)
        assertEquals(setOf("rec-1"), restored.panelState.expandedRowIds)
        assertEquals(12 to 44, restored.scroll.restore(listOf("acct-a", null, null, 0L, "bench-root")))
        assertEquals(1, restored.recordTable!!.rows.size)

        // Different project and different account must never see keyA1's state or benchmark cache.
        val stateA2 = cache.getOrPut(keyA2)
        assertEquals("", stateA2.panelState.query)
        assertNull(stateA2.recordTable)
        val stateB1 = cache.getOrPut(keyB1)
        assertEquals("", stateB1.panelState.query)
        assertNull(stateB1.recordTable)

        assertNotNull(cache.findBenchmarkRecord("acct-a", null, "rec-1"))
        assertNull(cache.findBenchmarkRecord("acct-a", "proj-1", "rec-1"))
        assertNull(cache.findBenchmarkRecord("acct-b", null, "rec-1"))
        assertNull(cache.findBenchmarkRecord("acct-a", null, "rec-1", permission = 1L))

        // Access keyA1 again so keyA2 becomes the least-recently used entry, then insert 4th key.
        assertSame(stateA1, cache.get(keyA1))
        cache.getOrPut(keyA3)
        assertEquals(3, cache.size())
        assertTrue(cache.contains(keyA1))
        assertTrue(cache.contains(keyB1))
        assertTrue(cache.contains(keyA3))
        assertFalse("Oldest unused page must be evicted", cache.contains(keyA2))
    }

    @Test
    fun mergeRecordTableUpdateNeverShrinksDuringReloadAndReplacesOnCompletionOrRetainsOnFailure() {
        val cols = benchmarkColumns()
        val target = benchmarkTarget()
        val initialRows = (1..29).map { idx ->
            benchmarkRow("rec-$idx", "Model-$idx", tps = 50.0 + idx)
        }
        val cached = RecordTableData(
            target = target,
            columns = cols,
            rows = initialRows,
            hiddenIds = initialRows.mapTo(mutableSetOf()) { it.node.id },
            loadedCount = 29,
            totalCount = 29,
            loadingMore = false,
        )

        // Progressive 4/29 emission must keep all 29 rows intact.
        val partial4 = cached.copy(
            rows = initialRows.take(4),
            hiddenIds = initialRows.take(4).mapTo(mutableSetOf()) { it.node.id },
            loadedCount = 4,
            totalCount = 29,
            loadingMore = true,
        )
        val duringReload = mergeRecordTableUpdate(cached, partial4)!!
        assertEquals(29, duringReload.rows.size)
        assertEquals(initialRows.map { it.node.id }, duringReload.rows.map { it.node.id })
        assertTrue(duringReload.loadingMore)
        assertEquals(4, duringReload.loadedCount)
        assertEquals(29, duringReload.totalCount)

        // On failure during reload, previous 29 rows stay and loadingMore clears.
        val afterFailure = retainRecordTableOnFailure(duringReload)!!
        assertEquals(29, afterFailure.rows.size)
        assertFalse(afterFailure.loadingMore)

        // On completed reload: deleted row disappears and edited value updates.
        val updatedRows = initialRows.drop(1).map { row ->
            if (row.node.id == "rec-2") benchmarkRow("rec-2", "Model-2", tps = 199.9) else row
        }
        val completed = cached.copy(
            rows = updatedRows,
            hiddenIds = updatedRows.mapTo(mutableSetOf()) { it.node.id },
            loadedCount = 28,
            totalCount = 28,
            loadingMore = false,
        )
        val replaced = mergeRecordTableUpdate(duringReload, completed)!!
        assertEquals(28, replaced.rows.size)
        assertFalse(replaced.loadingMore)
        assertFalse(replaced.rows.any { it.node.id == "rec-1" })
        assertEquals(199.9, replaced.rows.first { it.node.id == "rec-2" }.numbers["c-tps"]!!, 0.0001)
    }

    @Test
    fun loadRecordTableReportsFailureOnNetworkErrorWithoutWipingPreviousTableAndReflects404Deletion() = runBlocking {
        val parentRaw = nodeJson("bench-root", "ローカルLLMベンチマーク", null)
            .put("display_props", JSONObject().put("supertag_app", BENCHMARK_APP_KEY))
        val r1Raw = nodeJson("rec-1", "ModelA")
        val r2Raw = nodeJson("rec-2", "ModelB")
        val tag = JSONObject()
            .put("id", "tag-bench").put("name", "モデルベンチマーク").put("system_key", BENCHMARK_APP_KEY)
        val fTps = JSONObject().put("id", "f-tps").put("supertag_id", "tag-bench")
            .put("name", "生成速度").put("field_type", "number").put("system_key", "model_benchmark_tokens_per_second")
        val branch = parsePage(
            JSONObject().put("parent", parentRaw).put("nodes", JSONArray(listOf(r1Raw, r2Raw))).put("has_children_ids", JSONArray()),
            "bench-root", null, offline = false,
        )

        // Partial network failure (rec-2 throws IOException) must invoke onFailure so existing cached table is preserved.
        val failingClient = fakeClient { method, args ->
            when (method) {
                "localRows" -> emptyList<JSONObject>()
                "get" -> {
                    val path = args[0] as String
                    if (path.endsWith("/rec-1")) {
                        JsonReply(JSONObject()
                            .put("node", r1Raw)
                            .put("supertags", JSONArray(listOf(tag)))
                            .put("fields", JSONArray(listOf(fTps)))
                            .put("supertag_fields", JSONArray())
                            .put("field_values", JSONArray(listOf(
                                JSONObject().put("node_id", "rec-1").put("field_id", "f-tps").put("value_number", 65.0),
                            ))))
                    } else {
                        throw IOException("timeout")
                    }
                }
                else -> error("unexpected: $method")
            }
        }
        var failureCalls = 0
        val updates = mutableListOf<RecordTableData?>()
        loadRecordTable(
            client = failingClient,
            page = branch,
            project = null,
            knownTags = listOf(tag),
            previousRowIds = setOf("rec-1", "rec-2"),
            onFailure = { failureCalls++ },
            onUpdate = { updates.add(it) },
        )
        assertEquals(1, failureCalls)
        assertTrue("Final update must not overwrite existing table on network failure", updates.none { it == null || !it.loadingMore })

        // Explicit 404 on rec-2 is treated as deletion, not network failure, so only rec-1 remains.
        val deletedClient = fakeClient { method, args ->
            when (method) {
                "localRows" -> emptyList<JSONObject>()
                "get" -> {
                    val path = args[0] as String
                    if (path.endsWith("/rec-1")) {
                        JsonReply(JSONObject()
                            .put("node", r1Raw)
                            .put("supertags", JSONArray(listOf(tag)))
                            .put("fields", JSONArray(listOf(fTps)))
                            .put("supertag_fields", JSONArray())
                            .put("field_values", JSONArray(listOf(
                                JSONObject().put("node_id", "rec-1").put("field_id", "f-tps").put("value_number", 72.0),
                            ))))
                    } else {
                        throw RequestError(404)
                    }
                }
                else -> error("unexpected: $method")
            }
        }
        var deletedFailures = 0
        val deletedUpdates = mutableListOf<RecordTableData?>()
        loadRecordTable(
            client = deletedClient,
            page = branch,
            project = null,
            knownTags = listOf(tag),
            previousRowIds = setOf("rec-1", "rec-2"),
            onFailure = { deletedFailures++ },
            onUpdate = { deletedUpdates.add(it) },
        )
        assertEquals(0, deletedFailures)
        val finalTable = deletedUpdates.last()!!
        assertFalse(finalTable.loadingMore)
        assertEquals(listOf("rec-1"), finalTable.rows.map { it.node.id })
        assertEquals(72.0, finalTable.rows.single().numbers["f-tps"]!!, 0.0001)
    }

    @Test
    fun benchmarkFocusTargetCalculatesListIndexClearsHidingQueryAndConsumesOnce() {
        val cols = benchmarkColumns()
        val rFast = benchmarkRow("r-fast", "FastModel", tps = 120.0, ttft = 0.9)
        val rMid = benchmarkRow("r-mid", "MidModel", tps = 80.0, ttft = 0.2)
        val rSlow = benchmarkRow("r-slow", "SlowModel", tps = 40.0, ttft = 0.5)
        val all = listOf(rSlow, rFast, rMid)

        // Sorted by tokens_per_second desc: [r-fast (0), r-mid (1), r-slow (2)]
        // With prefixItemCount=1 (title header) + 2 (bench-header, bench-records-sort) => r-slow is at index 5.
        val tSlow = prepareBenchmarkFocusTarget(
            allRows = all,
            columns = cols,
            query = "",
            sortKey = "model_benchmark_tokens_per_second",
            descending = true,
            targetRowId = "r-slow",
            prefixItemCount = 1,
        )!!
        assertFalse(tSlow.clearQuery)
        assertEquals(2, tSlow.rowIndex)
        assertEquals(5, tSlow.listItemIndex)

        // Sorted by TTFT (lower is better): [r-mid (0), r-slow (1), r-fast (2)]
        val tMid = prepareBenchmarkFocusTarget(
            allRows = all,
            columns = cols,
            query = "",
            sortKey = "model_benchmark_ttft_seconds",
            descending = true,
            targetRowId = "r-mid",
            prefixItemCount = 1,
        )!!
        assertFalse(tMid.clearQuery)
        assertEquals(0, tMid.rowIndex)
        assertEquals(3, tMid.listItemIndex)

        // When current query hides the target record, clearQuery becomes true and index uses all rows.
        val tHidden = prepareBenchmarkFocusTarget(
            allRows = all,
            columns = cols,
            query = "FastModel",
            sortKey = "model_benchmark_tokens_per_second",
            descending = true,
            targetRowId = "r-mid",
            prefixItemCount = 1,
        )!!
        assertTrue(tHidden.clearQuery)
        assertEquals(1, tHidden.rowIndex)
        assertEquals(4, tHidden.listItemIndex)

        // Non-existent id returns null.
        assertNull(
            prepareBenchmarkFocusTarget(all, cols, "", "model_benchmark_tokens_per_second", true, "missing", 1),
        )

        // RecordPanelState.focusRecord sets tab, expands card, increments request id, and clears once consumed.
        val panel = RecordPanelState()
        panel.focusRecord("r-slow")
        assertEquals(BenchmarkViewTab.RECORDS, panel.benchmarkTab)
        assertTrue("r-slow" in panel.expandedRowIds)
        assertEquals("r-slow", panel.pendingScrollRowId)
        assertEquals(1, panel.pendingScrollRequestId)
        panel.consumePendingScroll()
        assertNull(panel.pendingScrollRowId)
        assertEquals(1, panel.pendingScrollRequestId)
    }

    @Test
    fun remainingRecordDetailColumnsAndBenchmarkExtraColumnsAvoidDuplicates() {
        val all = listOf(
            RecordColumn("f1", "項目1", "text", "k1"),
            RecordColumn("f2", "項目2", "number", "k2"),
            RecordColumn("f3", "項目3", "options", "k3"),
            RecordColumn("f4", "項目4", "date", "k4"),
            RecordColumn("f5", "項目5", "text", "k5"),
            RecordColumn("f6", "項目6", "text", "k6"),
        )
        val summary = all.take(4)
        val remaining = remainingRecordDetailColumns(all, summary)
        assertEquals(listOf("f5", "f6"), remaining.map { it.id })
        assertTrue(remaining.none { col -> summary.any { it.id == col.id } })

        // When all columns are already in summary, detail list is empty.
        assertTrue(remainingRecordDetailColumns(all.take(3), all.take(3)).isEmpty())

        // Benchmark extra columns exclude known metric & meta keys and blank cells.
        val benchCols = benchmarkColumns() + listOf(
            RecordColumn("c-quant", "量子化", "text", "model_benchmark_quantization"),
            RecordColumn("c-tools", "ツール呼び出し数", "number", "model_benchmark_tool_calls"),
            RecordColumn("c-empty", "空メモ", "text", "custom_empty"),
        )
        val row = RecordRow(
            node = Node(nodeJson("r1", "Test")),
            cells = mapOf(
                "c-model" to "Qwen3-32B",
                "c-tps" to "92.4",
                "c-quant" to "Q4_K_M",
                "c-tools" to "5",
                "c-empty" to "",
            ),
            numbers = mapOf("c-tps" to 92.4, "c-tools" to 5.0),
        )
        assertEquals(listOf("c-quant", "c-tools"), benchmarkExtraColumns(benchCols, row).map { it.id })
    }

    @Test
    fun benchmarkRecordSummaryBuildsValuesOnlyForBenchmarkSupertagAndMatchesRowAndNodeDetail() = runBlocking {
        val benchTag = JSONObject()
            .put("id", "tag-bench")
            .put("name", "モデルベンチマーク")
            .put("system_key", BENCHMARK_APP_KEY)
        val otherTag = JSONObject()
            .put("id", "tag-doc")
            .put("name", "個人書類")
            .put("system_key", "personal_document")

        val fields = listOf(
            JSONObject().put("id", "f-model").put("supertag_id", "tag-bench").put("name", "モデル名").put("field_type", "text").put("system_key", BENCHMARK_MODEL_KEY).put("sort_order", 1.0),
            JSONObject().put("id", "f-quant").put("supertag_id", "tag-bench").put("name", "量子化").put("field_type", "text").put("system_key", "").put("sort_order", 2.0),
            JSONObject().put("id", "f-suite").put("supertag_id", "tag-bench").put("name", "試験種別").put("field_type", "text").put("system_key", BENCHMARK_SUITE_KEY).put("sort_order", 3.0),
            JSONObject().put("id", "f-char").put("supertag_id", "tag-bench").put("name", "キャラクター").put("field_type", "text").put("system_key", BENCHMARK_CHARACTER_KEY).put("sort_order", 4.0),
            JSONObject().put("id", "f-date").put("supertag_id", "tag-bench").put("name", "計測日").put("field_type", "date").put("system_key", BENCHMARK_MEASURED_AT_KEY).put("sort_order", 5.0),
            JSONObject().put("id", "f-tps").put("supertag_id", "tag-bench").put("name", "生成速度").put("field_type", "number").put("system_key", "model_benchmark_tokens_per_second").put("sort_order", 6.0),
            JSONObject().put("id", "f-ttft").put("supertag_id", "tag-bench").put("name", "TTFT").put("field_type", "number").put("system_key", "model_benchmark_ttft_seconds").put("sort_order", 7.0),
            JSONObject().put("id", "f-vram").put("supertag_id", "tag-bench").put("name", "VRAM").put("field_type", "number").put("system_key", "model_benchmark_vram_gb").put("sort_order", 8.0),
            JSONObject().put("id", "f-comp").put("supertag_id", "tag-bench").put("name", "完了時間").put("field_type", "number").put("system_key", "model_benchmark_completion_seconds").put("sort_order", 9.0),
            JSONObject().put("id", "f-cont").put("supertag_id", "tag-bench").put("name", "継続率").put("field_type", "number").put("system_key", "model_benchmark_continue_rate").put("sort_order", 10.0),
        )
        val fieldValues = listOf(
            JSONObject().put("node_id", "rec-1").put("field_id", "f-model").put("value_text", "Qwen3-32B"),
            JSONObject().put("node_id", "rec-1").put("field_id", "f-quant").put("value_text", "Q4_K_M"),
            JSONObject().put("node_id", "rec-1").put("field_id", "f-suite").put("value_text", "会話試験"),
            JSONObject().put("node_id", "rec-1").put("field_id", "f-char").put("value_text", "琴葉葵（kotonoha_aoi）"),
            JSONObject().put("node_id", "rec-1").put("field_id", "f-date").put("value_datetime", "2026-12-27T10:00:00Z"),
            JSONObject().put("node_id", "rec-1").put("field_id", "f-tps").put("value_number", 104.25),
            JSONObject().put("node_id", "rec-1").put("field_id", "f-ttft").put("value_number", 0.35),
            JSONObject().put("node_id", "rec-1").put("field_id", "f-vram").put("value_number", JSONObject.NULL),
            JSONObject().put("node_id", "rec-1").put("field_id", "f-cont").put("value_number", 90.0),
        )
        val recRaw = nodeJson("rec-1", "Qwen3-32B 会話試験")
        val benchDetail = JSONObject()
            .put("node", recRaw)
            .put("supertags", JSONArray(listOf(benchTag)))
            .put("fields", JSONArray(fields))
            .put("supertag_fields", JSONArray())
            .put("field_values", JSONArray(fieldValues))

        val summary = buildBenchmarkRecordSummaryFromNodeDetail("rec-1", benchDetail)!!
        assertEquals(
            listOf(
                BenchmarkDetailItem("生成速度", "104.25 tok/s", isNumeric = true),
                BenchmarkDetailItem("TTFT", "0.35 秒", isNumeric = true),
                BenchmarkDetailItem("継続率", "90%", isNumeric = true),
            ),
            summary.metrics,
        )
        assertEquals(
            listOf(
                BenchmarkDetailItem("モデル名", "Qwen3-32B"),
                BenchmarkDetailItem("試験種別", "会話試験"),
                BenchmarkDetailItem("キャラクター", "琴葉葵"),
                BenchmarkDetailItem("計測日", "2026-12-27"),
                BenchmarkDetailItem("量子化", "Q4_K_M"),
            ),
            summary.conditions,
        )

        // Non-benchmark supertag page must return null.
        val otherDetail = JSONObject()
            .put("node", recRaw)
            .put("supertags", JSONArray(listOf(otherTag)))
            .put("fields", JSONArray(fields))
            .put("supertag_fields", JSONArray())
            .put("field_values", JSONArray(fieldValues))
        assertNull(buildBenchmarkRecordSummaryFromNodeDetail("rec-1", otherDetail))

        // Online loader returns loaded=true with summary; network failure returns loaded=false.
        val okClient = fakeClient { method, _ ->
            assertEquals("get", method)
            JsonReply(benchDetail)
        }
        val okResult = loadBenchmarkRecordSummary(okClient, Node(recRaw), offline = false)
        assertTrue(okResult.loaded)
        assertEquals(summary, okResult.summary)

        val errClient = fakeClient { _, _ -> throw IOException("offline") }
        val errResult = loadBenchmarkRecordSummary(errClient, Node(recRaw), offline = false)
        assertFalse(errResult.loaded)
        assertNull(errResult.summary)
    }

    @Test
    fun benchmarkAxisLabelsUseNaturalJapanese() {
        assertEquals("モデル", BenchmarkAxis.MODEL.label)
        assertEquals("モデル別", BenchmarkAxis.MODEL.groupLabel)
        assertEquals("キャラクター", BenchmarkAxis.CHARACTER.label)
        assertEquals("キャラクター別", BenchmarkAxis.CHARACTER.groupLabel)
        assertEquals("試験", BenchmarkAxis.SUITE.label)
        assertEquals("試験別", BenchmarkAxis.SUITE.groupLabel)
    }

    @Test
    fun computeMetricBarScaleCapsOutliersAndHandlesEdgeCases() {
        // Extreme outlier (TTFT: 0.01..0.5 vs 14.82) caps scale to readable range while keeping bars linear
        val ttftScale = computeMetricBarScale(listOf(0.01, 0.08, 0.15, 0.25, 0.35, 0.5, 14.82), " 秒")
        assertTrue(ttftScale.isCapped)
        assertEquals(0.6, ttftScale.capValue, 0.0001)
        assertTrue(ttftScale.isOverflow(14.82))
        assertFalse(ttftScale.isOverflow(0.5))
        assertEquals(1f, ttftScale.fraction(14.82), 0.0001f)
        assertEquals((0.3 / 0.6).toFloat(), ttftScale.fraction(0.3), 0.0001f)
        assertEquals((0.5 / 0.6).toFloat(), ttftScale.fraction(0.5), 0.0001f)

        // Speed distribution with extreme outlier (1280.5 vs 1.85..457.05) caps around 500
        val speedScale = computeMetricBarScale(
            listOf(1.85, 25.0, 42.25, 80.0, 110.0, 140.0, 160.0, 395.2, 457.05, 1280.5),
            " tok/s",
        )
        assertTrue(speedScale.isCapped)
        assertTrue(speedScale.capValue >= 457.05 && speedScale.capValue < 1280.5)
        assertTrue(speedScale.isOverflow(1280.5))
        assertFalse(speedScale.isOverflow(457.05))

        // No outlier: behaves identically to raw maxValue
        val normalScale = computeMetricBarScale(listOf(10.0, 20.0, 35.0, 50.0, 75.0), " tok/s")
        assertFalse(normalScale.isCapped)
        assertEquals(75.0, normalScale.capValue, 0.0001)
        assertFalse(normalScale.isOverflow(75.0))

        // Percentage metric within 0..100 stays uncapped at 100
        val pctScale = computeMetricBarScale(listOf(5.0, 10.0, 95.0), "%")
        assertFalse(pctScale.isCapped)
        assertEquals(100.0, pctScale.capValue, 0.0001)

        // Single value
        val singleScale = computeMetricBarScale(listOf(14.82), " 秒")
        assertFalse(singleScale.isCapped)
        assertEquals(14.82, singleScale.capValue, 0.0001)

        // All identical values
        val sameScale = computeMetricBarScale(listOf(5.0, 5.0, 5.0, 5.0), " GB")
        assertFalse(sameScale.isCapped)
        assertEquals(5.0, sameScale.capValue, 0.0001)

        // Zeros only
        val allZero = computeMetricBarScale(listOf(0.0, 0.0), " 秒")
        assertFalse(allZero.isCapped)
        assertEquals(0.0, allZero.capValue, 0.0001)
        assertEquals(0f, allZero.fraction(0.0), 0.0001f)

        // Zeros with single positive value: cannot cap against zeros alone
        val zerosAndOne = computeMetricBarScale(listOf(0.0, 0.0, 10.0), " 秒")
        assertFalse(zerosAndOne.isCapped)
        assertEquals(10.0, zerosAndOne.capValue, 0.0001)

        // Zeros mixed with normal values and an outlier
        val zeroWithOutlier = computeMetricBarScale(listOf(0.0, 0.1, 0.2, 0.3, 12.0), " 秒")
        assertTrue(zeroWithOutlier.isCapped)
        assertTrue(zeroWithOutlier.capValue in 0.3..1.0)
        assertEquals(0f, zeroWithOutlier.fraction(0.0), 0.0001f)
        assertTrue(zeroWithOutlier.isOverflow(12.0))

        // Also propagated to aggregateBenchmarkMetric and computeRowRanks
        val cols = benchmarkColumns()
        val rows = listOf(
            benchmarkRow("r1", "M1", ttft = 0.05),
            benchmarkRow("r2", "M2", ttft = 0.2),
            benchmarkRow("r3", "M3", ttft = 0.35),
            benchmarkRow("r4", "M4", ttft = 0.5),
            benchmarkRow("r5", "Outlier", ttft = 14.82),
        )
        val ttftSpec = BENCHMARK_METRICS.first { it.systemKey == "model_benchmark_ttft_seconds" }
        val summary = aggregateBenchmarkMetric(rows, cols, ttftSpec, BenchmarkAxis.MODEL)
        assertTrue(summary.barScale.isCapped)
        assertTrue(summary.barScale.isOverflow(14.82))
        val outlierRank = computeRowRanks(rows.last(), rows, cols).first { it.metric.systemKey == ttftSpec.systemKey }
        assertTrue(outlierRank.barScale.isCapped)
        assertTrue(outlierRank.barScale.isOverflow(14.82))
    }

    @Test
    fun scatterLogAxisAndContinueRateYAxisHandleRangesTicksSinglePointSameValuesAndNonPositive() {
        // Log axis spanning multiple orders of magnitude (1.85 .. 1280.5)
        val axis = computeScatterLogAxis(listOf(1.85, 10.0, 42.25, 100.0, 457.05, 1280.5))
        assertEquals(1.0, axis.minValue, 0.0001)
        assertEquals(2000.0, axis.maxValue, 0.0001)
        assertEquals(listOf(1.0, 10.0, 100.0, 1000.0, 2000.0), axis.ticks)
        assertEquals(0f, axis.fraction(1.0), 0.0001f)
        assertEquals(1f, axis.fraction(2000.0), 0.0001f)
        // Equal log steps between 1->10, 10->100, 100->1000
        val step1 = axis.fraction(10.0) - axis.fraction(1.0)
        val step2 = axis.fraction(100.0) - axis.fraction(10.0)
        val step3 = axis.fraction(1000.0) - axis.fraction(100.0)
        assertEquals(step1, step2, 0.001f)
        assertEquals(step2, step3, 0.001f)
        assertEquals(0f, axis.fraction(0.0), 0.0001f)
        assertEquals(0f, axis.fraction(-5.0), 0.0001f)

        // Single point and all identical values must not divide by zero
        val singleAxis = computeScatterLogAxis(listOf(50.0))
        assertTrue(singleAxis.minValue > 0.0 && singleAxis.maxValue > singleAxis.minValue)
        assertEquals(0.5f, singleAxis.fraction(50.0), 0.0001f)

        val sameAxis = computeScatterLogAxis(listOf(80.0, 80.0, 80.0))
        assertTrue(sameAxis.minValue > 0.0 && sameAxis.maxValue > sameAxis.minValue)
        assertEquals(0.5f, sameAxis.fraction(80.0), 0.0001f)

        // Zero or negative speeds are excluded and counted by prepareScatterPlotData
        val cols = benchmarkColumns()
        val scatterInput = buildSpeedContinueScatter(
            listOf(
                benchmarkRow("p-zero", "ZeroModel", tps = 0.0, continueRate = 90.0),
                benchmarkRow("p-neg", "NegModel", tps = -12.0, continueRate = 85.0),
                benchmarkRow("p-ok1", "Ok1", tps = 10.0, continueRate = 72.0),
                benchmarkRow("p-ok2", "Ok2", tps = 1000.0, continueRate = 100.0),
            ),
            cols,
        )
        val plot = prepareScatterPlotData(scatterInput)
        assertEquals(2, plot.excludedNonPositiveCount)
        assertEquals(listOf("p-ok1", "p-ok2"), plot.points.map { it.row.node.id })
        assertEquals(10.0, plot.xAxis.minValue, 0.0001)
        assertEquals(1000.0, plot.xAxis.maxValue, 0.0001)
        assertEquals(listOf(10.0, 100.0, 1000.0), plot.xAxis.ticks)
        assertEquals(0.5f, plot.xAxis.fraction(100.0), 0.0001f)

        // Y-axis lower bound rounds down cleanly to 10% floor, caps at 90% when all 100%
        assertEquals(70.0, plot.yAxis.minPercent, 0.0001)
        assertEquals(100.0, plot.yAxis.maxPercent, 0.0001)
        assertEquals(0f, plot.yAxis.fraction(70.0), 0.0001f)
        assertEquals(1f, plot.yAxis.fraction(100.0), 0.0001f)
        assertEquals((2.0 / 30.0).toFloat(), plot.yAxis.fraction(72.0), 0.001f)

        val allHundredY = computeContinueRateYAxis(listOf(100.0, 100.0))
        assertEquals(90.0, allHundredY.minPercent, 0.0001)
        assertEquals(100.0, allHundredY.maxPercent, 0.0001)
        assertEquals(1f, allHundredY.fraction(100.0), 0.0001f)

        val singleZeroY = computeContinueRateYAxis(listOf(0.0))
        assertEquals(0.0, singleZeroY.minPercent, 0.0001)
        assertEquals(0f, singleZeroY.fraction(0.0), 0.0001f)
    }

    @Test
    fun shouldLoadBenchmarkRecordSummarySkipsPlainPagesWhenKnownTagsLackBenchmarkTag() {
        val plainNode = Node(nodeJson("n-plain", "議事録"))
        val searchNode = Node(nodeJson("n-search", "検索").put("node_type", "search"))
        val otherTag = JSONObject().put("id", "t-doc").put("name", "個人書類").put("system_key", "personal_document")
        val benchTag = JSONObject().put("id", "t-bench").put("name", "モデルベンチマーク").put("system_key", BENCHMARK_APP_KEY)

        // Known tags loaded without model_benchmark -> skip network request on plain pages
        assertFalse(
            shouldLoadBenchmarkRecordSummary(
                node = plainNode,
                eagerRecordTable = false,
                knownTags = listOf(otherTag),
                hasExistingSummary = false,
            ),
        )

        // Known tags include model_benchmark -> fetch summary
        assertTrue(
            shouldLoadBenchmarkRecordSummary(
                node = plainNode,
                eagerRecordTable = false,
                knownTags = listOf(otherTag, benchTag),
                hasExistingSummary = false,
            ),
        )

        // Known tags not yet loaded -> keep fetching
        assertTrue(
            shouldLoadBenchmarkRecordSummary(
                node = plainNode,
                eagerRecordTable = false,
                knownTags = emptyList(),
                hasExistingSummary = false,
            ),
        )

        // Arrived from benchmark list or previously displayed summary -> keep fetching even if knownTags lacks it
        assertTrue(
            shouldLoadBenchmarkRecordSummary(
                node = plainNode,
                eagerRecordTable = false,
                knownTags = listOf(otherTag),
                hasExistingSummary = true,
            ),
        )

        // Root, search, or eager record table pages never fetch single-record summary
        assertFalse(shouldLoadBenchmarkRecordSummary(null, false, listOf(benchTag), false))
        assertFalse(shouldLoadBenchmarkRecordSummary(searchNode, false, listOf(benchTag), false))
        assertFalse(shouldLoadBenchmarkRecordSummary(plainNode, true, listOf(benchTag), true))
    }

    @Test fun benchmarkHeaderAndBarRowLabelsFollowCompactRules() {
        assertEquals("記録（29）", benchmarkRecordsTabLabel(29, 29, filtering = false))
        assertEquals("記録（4/29）", benchmarkRecordsTabLabel(4, 29, filtering = true))
        assertNull(benchmarkBarSampleLabel(0))
        assertNull(benchmarkBarSampleLabel(1))
        assertEquals("2件平均", benchmarkBarSampleLabel(2))
        assertEquals("10件平均", benchmarkBarSampleLabel(10))
        assertEquals("28/29件に記録・行を押すと絞り込み", benchmarkComparisonSubtitle(28, 29))
    }

    @Test fun chooseModelNameWrapIndexSplitsAtDelimiterWithoutInvisibleChars() {
        val longEdama = "Edama-Petit-0.1-31B-A3B-Roleplay-JA-MXFP4_MOE"
        val wrapEdama = chooseModelNameWrapIndex(longEdama) { it.length <= 28 }
        assertNotNull(wrapEdama)
        val line1 = longEdama.substring(0, wrapEdama!!)
        val line2 = longEdama.substring(wrapEdama)
        assertEquals(longEdama, line1 + line2)
        assertTrue(line1.length <= 28)
        assertTrue(line2.length <= 28)
        assertTrue(line1.last() in charArrayOf('-', '_', '.'))
        assertFalse(line1.contains('\u200B'))
        assertFalse(line2.contains('\u200B'))

        val longQwen = "Qwen3-32B-Instruct-2512-Q6_K_L-GGUF"
        val wrapQwen = chooseModelNameWrapIndex(longQwen) { it.length <= 28 }
        assertNotNull(wrapQwen)
        assertEquals("Qwen3-32B-Instruct-2512-Q6_", longQwen.substring(0, wrapQwen!!))
        assertEquals("K_L-GGUF", longQwen.substring(wrapQwen))

        // Short name that already fits needs no split
        assertNull(chooseModelNameWrapIndex("Short-Model") { it.length <= 28 })

        // Underscore and dot are valid break candidates
        val underscoreName = "model_alpha_beta_gamma_delta"
        val wrapUnderscore = chooseModelNameWrapIndex(underscoreName) { it.length <= 14 }
        assertNotNull(wrapUnderscore)
        assertEquals("model_alpha_", underscoreName.substring(0, wrapUnderscore!!))

        // Narrow 320dp-equivalent line width still splits at delimiter without losing characters
        val narrowWrap = chooseModelNameWrapIndex(longEdama) { it.length <= 20 }
        assertNotNull(narrowWrap)
        val narrowLine1 = longEdama.substring(0, narrowWrap!!)
        val narrowLine2 = longEdama.substring(narrowWrap)
        assertEquals(longEdama, narrowLine1 + narrowLine2)
        assertTrue(narrowLine1.length <= 20)
        assertTrue(narrowLine1.last() in charArrayOf('-', '_', '.'))
        assertTrue(narrowLine2.isNotEmpty())
    }
}
